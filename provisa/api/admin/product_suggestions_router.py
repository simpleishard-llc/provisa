# Copyright (c) 2026 Kenneth Stott
# Canary: 0b7f3d18-2e95-4c6a-9d41-5a8c1e7f2b63
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Suggesting a data product from listed tables, over HTTP (REQ-2180, amended 2026-10-28,
SUGGEST A PRODUCT FROM A LISTED TABLE).

* A signed-in reader suggests a product from tables of one domain the catalog lists to them,
  stating why (provisa.core.repositories.product_suggestion); a table they do not see is refused
  by name.
* The suggestion goes to the domain's data product owners and data stewards, as their entitlement
  rows name them (provisa.entitlements.owners), and each with an address is emailed through the
  org mail channel. A domain with no owner or steward has no one to receive it, and is refused.
* Suggestions are counted per table (amended 2026-11-24): the counts, and each table's
  suggestions, answer the domains whose suggestions go to the caller -- those they steward and
  those holding a data product they own. The Tables page shows a count as a badge on its table,
  which opens that table's suggestions.
* Whoever receives a suggestion records what came of it (REQ-2340): a product built from it, its
  tables added to an existing product -- either way the named product holds them, joined here where
  they are not members yet -- or declined with a reason. Its suggester is told by email and reads
  the outcome in their own suggestions.
"""

# Requirements: REQ-2180, REQ-2153, REQ-2219, REQ-2340

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

from fastapi import APIRouter, Request
from pydantic import BaseModel
from sqlalchemy import select

from provisa.api.admin._guards import require_active_org_id
from provisa.api.admin.capabilities import allowed_domains_request
from provisa.api.errors import ApiError
from provisa.core.repositories import product_suggestion as suggestions
from provisa.core.repositories.product_suggestion import SuggestionRefused

router = APIRouter(prefix="/admin/product-suggestions", tags=["admin"])

_ANONYMOUS = "anonymous"
#: The mail kind a suggestion's notices are recorded under (provisa.core.mail_stats).
MAIL_KIND = "product_suggestion"


class SuggestionBody(BaseModel):
    """Tables of one domain, by the names the catalog lists them under, and why a product of
    them is wanted."""

    domain_id: str
    tables: list[str]
    reason: str


class OutcomeBody(BaseModel):
    """What came of a suggestion: ``built`` and ``added`` name the product, ``declined`` why."""

    outcome: suggestions.Outcome
    product_id: str | None = None
    reason: str | None = None


def _state() -> Any:
    from provisa.api.app import state

    if state.model_db is None:
        raise ApiError(503, "product_suggestion.database_not_connected", "Database not connected")
    return state


def _suggester(request: Request) -> str:
    user_id = getattr(getattr(request.state, "identity", None), "user_id", _ANONYMOUS)
    if user_id == _ANONYMOUS:
        raise ApiError(
            401,
            "product_suggestion.sign_in_required",
            "a product is suggested by a signed-in reader",
        )
    return str(user_id)


def _refused(refused: SuggestionRefused) -> ApiError:
    error = ApiError(refused.status, refused.code, str(refused))
    error.params = dict(refused.params)
    return error


async def _receivers(conn: Any) -> dict[str, set[str]]:
    """domain id -> its data stewards and the owners of its data products, by user id."""
    from provisa.core.schema_org import data_products
    from provisa.entitlements.owners import DOMAINS, holders, product_owners

    out: dict[str, set[str]] = {
        d: set(people) for d, people in (await holders(conn, DOMAINS)).items()
    }
    owners = await product_owners(conn)
    products = (
        await conn.execute_core(select(data_products.c.id, data_products.c.domain_id))
    ).fetchall()
    for product in products:
        out.setdefault(product.domain_id, set()).update(owners.get(product.id, ()))
    return out


async def recipients_of(conn: Any, domain_id: str) -> list[str]:
    """The domain's data stewards and the owners of its data products, by user id, sorted."""
    return sorted((await _receivers(conn)).get(domain_id, ()))


async def received_domains(conn: Any, user_id: str) -> frozenset[str]:
    """The domains whose suggestions go to ``user_id``: those they steward, and those holding a
    data product they own."""
    return frozenset(d for d, people in (await _receivers(conn)).items() if user_id in people)


def notice_text(org_id: str, suggestion: dict) -> tuple[str, str]:
    """The subject and body of the email a suggestion sends its recipients."""
    tables = ", ".join(f"{suggestion['domain_id']}.{t}" for t in suggestion["tables"])
    subject = f"[Provisa] A data product is suggested from {tables}"
    body = (
        f"{suggestion['suggested_by']} suggests a data product in domain "
        f"{suggestion['domain_id']} of org {org_id}, from the listed tables {tables}.\n\n"
        f"Why: {suggestion['reason']}\n\n"
        "Build a product from it, add the tables to an existing product, or decline it with a "
        "reason.\n"
    )
    return subject, body


async def _tell(conn: Any, org_id: str, suggestion: dict) -> None:
    """Email each recipient with an address but the suggester; a recipient without one has the
    stored suggestion as their record, as every notice does."""
    from provisa.auth.role_grants import emails_of, send_notice

    emails = await emails_of(conn, suggestion["recipients"])
    subject, body = notice_text(org_id, suggestion)
    for person in suggestion["recipients"]:
        if person in emails and person != suggestion["suggested_by"]:
            await send_notice(org_id, emails[person], subject, body, kind=MAIL_KIND)


def outcome_text(org_id: str, suggestion: dict) -> tuple[str, str]:
    """The subject and body of the email telling a suggester what came of their suggestion."""
    tables = ", ".join(f"{suggestion['domain_id']}.{t}" for t in suggestion["tables"])
    what = {
        "built": f"The data product {suggestion['product_id']} was built from it.",
        "added": f"It was added to the data product {suggestion['product_id']}.",
        "declined": f"It was declined: {suggestion['decline_reason']}",
    }[suggestion["outcome"]]
    return (
        f"[Provisa] Your suggestion of a data product from {tables}",
        f"You suggested a data product in org {org_id} from {tables}.\n\n{what}\n",
    )


async def _tell_suggester(conn: Any, org_id: str, suggestion: dict) -> None:
    from provisa.auth.role_grants import emails_of, send_notice

    suggester = suggestion["suggested_by"]
    to = (await emails_of(conn, [suggester])).get(suggester)
    if to is not None and suggester != suggestion["decided_by"]:
        subject, body = outcome_text(org_id, suggestion)
        await send_notice(org_id, to, subject, body, kind=MAIL_KIND)


def _view(row: dict) -> dict:
    decided = row["decided_at"]
    return {
        **row,
        "created_at": row["created_at"].isoformat(),
        "decided_at": None if decided is None else decided.isoformat(),
    }


@router.post("")
async def suggest(body: SuggestionBody, request: Request) -> dict:
    """Suggest a data product from listed tables of one domain; it goes to the domain's owners
    and stewards, by email."""
    suggester = _suggester(request)
    org_id = require_active_org_id(request)
    reach = allowed_domains_request(request)
    state = _state()
    async with state.model_db.acquire() as conn:
        try:
            tables = await suggestions.seen_tables(conn, body.domain_id, body.tables, reach)
            recipients = await recipients_of(conn, body.domain_id)
            if not recipients:
                raise SuggestionRefused(
                    "product_suggestion.no_recipient",
                    f"domain {body.domain_id} has no data product owner or data steward to "
                    "receive a suggestion",
                    status=409,
                    domain=body.domain_id,
                )
            async with conn.transaction():
                stored = await suggestions.record(
                    conn,
                    domain_id=body.domain_id,
                    tables=tables,
                    suggested_by=suggester,
                    reason=body.reason,
                    recipients=recipients,
                )
        except SuggestionRefused as refused:
            raise _refused(refused) from refused
        await _tell(conn, org_id, stored)
    return _view(stored)


@router.get("/counts")
async def suggestion_counts(request: Request) -> list[dict]:
    """How many suggestions name each table of the domains whose suggestions go to the caller,
    most wanted first."""
    user_id = getattr(getattr(request.state, "identity", None), "user_id", _ANONYMOUS)
    # REQ-2180: anonymous callers own no domains; return [] rather than a 401 that the
    # browser logs as a console error (the Tables page loads this unconditionally).
    if user_id == _ANONYMOUS:
        return []
    state = _state()
    async with state.model_db.acquire() as conn:
        return await suggestions.counts(conn, await received_domains(conn, user_id))


@router.get("/mine")
async def my_suggestions(request: Request) -> list[dict]:
    """The suggestions the caller made, newest first, each with what came of it."""
    user_id = getattr(getattr(request.state, "identity", None), "user_id", _ANONYMOUS)
    if user_id == _ANONYMOUS:
        return []  # an anonymous caller suggests nothing, as it receives nothing (/counts)
    state = _state()
    async with state.model_db.acquire() as conn:
        return [_view(r) for r in await suggestions.of_suggester(conn, user_id)]


async def _join_product(request: Request, conn: Any, suggestion: dict, product_id: str) -> None:
    """Make the suggestion's tables members of the product, through the product's own membership
    write and its gate; a product holding them already is left as it is."""
    from provisa.api.admin.schema_mutation import _set_data_product_members
    from provisa.core.repositories import data_product as data_product_repo

    product = await data_product_repo.get(conn, product_id)
    if product is None or product["domain_id"] != suggestion["domain_id"]:
        raise ApiError(
            404,
            "product_suggestion.product_not_found",
            f"domain {suggestion['domain_id']} has no data product {product_id!r}",
            data_product=product_id,
            domain=suggestion["domain_id"],
        )
    held_tables = await data_product_repo.member_table_ids(conn, product_id)
    wanted = await suggestions.table_ids(conn, suggestion["id"])
    if set(wanted) <= set(held_tables):
        return
    info = SimpleNamespace(context={"request": request})
    try:
        joined = await _set_data_product_members(
            info,  # pyright: ignore[reportArgumentType]
            product_id,
            sorted({*held_tables, *wanted}),
            list(await data_product_repo.member_command_names(conn, product_id)),
        )
    except PermissionError as refused:
        raise ApiError(403, "auth.missing_capability", str(refused)) from refused
    if not joined.success:
        raise ApiError(409, str(joined.code), joined.message, **dict(joined.params or {}))


@router.post("/{suggestion_id}/outcome")
async def record_outcome(suggestion_id: int, body: OutcomeBody, request: Request) -> dict:
    """Record what came of a suggestion, for those it went to; its suggester is told."""
    decider = _suggester(request)
    org_id = require_active_org_id(request)
    state = _state()
    async with state.model_db.acquire() as conn:
        held = await suggestions.get(conn, suggestion_id)
        if held is None or held["domain_id"] not in await received_domains(conn, decider):
            raise ApiError(
                404,
                "product_suggestion.not_found",
                f"no suggestion {suggestion_id} came to you",
            )
        reason = (body.reason or "").strip()
        try:
            if held["outcome"] is not None:
                raise SuggestionRefused(
                    "product_suggestion.already_decided",
                    f"suggestion {suggestion_id} is already decided",
                    status=409,
                )
            if body.outcome == "declined":
                if not reason:
                    raise SuggestionRefused(
                        "product_suggestion.decline_reason_required",
                        "declining a suggestion states its reason",
                    )
            elif not body.product_id:
                raise SuggestionRefused(
                    "product_suggestion.product_required",
                    "a suggestion built or added names its data product",
                )
            else:
                await _join_product(request, conn, held, body.product_id)
            declined = body.outcome == "declined"
            decided = await suggestions.decide(
                conn,
                suggestion_id,
                body.outcome,
                product_id=None if declined else body.product_id,
                reason=reason if declined else None,
                by=decider,
            )
        except SuggestionRefused as refused:
            raise _refused(refused) from refused
        await _tell_suggester(conn, org_id, decided)
    return _view(decided)


@router.get("")
async def table_suggestions(domain_id: str, table_name: str, request: Request) -> list[dict]:
    """The suggestions naming one table, newest first, for its domain's stewards and data
    product owners; anyone else is refused."""
    reader = _suggester(request)
    state = _state()
    async with state.model_db.acquire() as conn:
        if domain_id not in await received_domains(conn, reader):
            raise ApiError(
                403,
                "product_suggestion.not_a_recipient",
                f"the suggestions of domain {domain_id} are read by its data stewards and data "
                "product owners",
                domain=domain_id,
            )
        rows = await suggestions.of_table(conn, domain_id, table_name)
    return [_view(r) for r in rows]
