# Copyright (c) 2026 Kenneth Stott
# Canary: e50b7d18-3a94-4c62-8f07-c1d96b2e4a75
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2281 rule 12: the Entities page's review of alias suggestions
(:mod:`provisa.entities.alias_review`), for the entities' stewards. Reading it changes nothing.
Accepting a name makes it a steward's alias of the canonical name picked; declining one makes it a
negative alias with the reason given, so it is never suggested again. Either refreshes the
entities it changed in the background, as a grounding change does."""

# Requirements: REQ-2281

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any, cast

from fastapi import APIRouter, Request

from provisa.api.admin.capabilities import allowed_domains_of
from provisa.api.admin.entities_router import (
    _is_steward,
    _pool,
    _refused,
    _refused_to,
    _require_reader,
    _require_steward,
    stewards,
)
from provisa.api.errors import ApiError
from provisa.entities import alias_review, groundings, store
from provisa.entities.model import EntityRefused

if TYPE_CHECKING:
    from provisa.api._entity_admission import KeptReads
    from provisa.core.database import Connection

router = APIRouter(prefix="/admin/entity-alias-review", tags=["admin"])


@dataclass
class _Reader:
    """One of the roles the caller acts as, alone: what it reads, and the domains it reaches."""

    reads: KeptReads
    allowed: frozenset[str] | None
    #: Whether a suggestion's evidence is shown because of it.
    showed: bool = False


async def _each_alone(conn: Connection, request: Request) -> list[_Reader]:
    """Each of the caller's roles that is a steward by itself (REQ-2281, amended 2026-12-30): what
    a person acting as several is shown is what one of them, alone, may be shown."""
    from provisa.api._entity_admission import kept_reads
    from provisa.api.app import state
    from provisa.security.meta_role import acting_roles

    identity, role = request.state.identity, request.state.role
    members = acting_roles(state, role)
    alone = {role: identity}
    if members != (role,):
        # One of several: not every role held, so nothing owning the environment adds (REQ-1528).
        alone = {m: replace(identity, acting_roles=[m], acts_as_all=False) for m in members}
    return [
        _Reader(await kept_reads(conn, r), allowed_domains_of(i))
        for r, i in alone.items()
        if stewards(i)
    ]


@router.get("")
async def review(request: Request) -> dict:
    """Every alias suggestion of every resolved entity, best first, each with the canonical names
    it may stand for, their scores and signals, and where it was seen, in the domains the caller
    reaches and from columns it reads as they are; the names seen only elsewhere are counted. A
    caller acting as several roles is shown what any one of them, alone, is. The
    suggestions are the stewards' to decide: another reader of the Entities domain is told it
    is not one of them, and no name."""
    return await suggested(request)


async def suggested(request: Request, name: str | None = None) -> dict:
    """:func:`review` of every resolved entity, or of ``name`` alone (REQ-2450)."""
    from provisa.api import _entity_tables
    from provisa.api._entity_admission import ALIASED, NAMED
    from provisa.api._entity_text import load_settings
    from provisa.entities.text.builtin import BY_KEY
    from provisa.entities.text.found import found_texts, found_values

    _require_reader(request)
    if not _is_steward(request):
        return {"can_decide": False, "suggestions": [], "hidden_count": 0}
    pool = await _pool()
    async with pool.acquire() as conn:
        c = cast("Connection", conn)
        fed: dict[str, set[str]] = {}
        for s in await groundings.entity_sources(c):
            fed.setdefault(s["entity"], set()).add(s["domain_id"])
        try:
            listed = [
                (e["term_id"], await store.entity_for_build(c, e["name"]))
                for e in await store.list_entities(c)
                if e["kind"] == "resolved" and name in (None, e["name"])
            ]
        except EntityRefused as exc:
            raise await _refused_to(request, c, exc) from exc
        against: dict[str, list[str]] = {}
        for key, setting in (await load_settings(c)).types.items():
            for resolved in setting.resolve_against:
                against.setdefault(resolved, []).append(BY_KEY[key].entity)
        # A name kept as its type, or made a row of an entity (REQ-2282, amended 2026-12-26).
        found = [v for v in await found_values(c) if v["approved"] or v["resolved_to"]]
        readers = await _each_alone(c, request)
        scanned = await found_texts(c)
    # REQ-2281 (amended 2026-12-14): a name found in text records no text it came from, so it is
    # shown only to a steward reading every text it may have come from (scanned now or at a build)
    # whole; judged, and its texts asked for, only where such a name would be shown.
    by_surface: dict[str, list[dict]] = {}
    for v in found:
        by_surface.setdefault(str(v["display_value"]), []).append(v)

    def reads_found(reads: KeptReads, surface: str) -> bool:
        """Whether the name written ``surface`` may be shown: as found for each type it is."""
        return all(reads.found_name(v, scanned) for v in by_surface[surface])

    def admits(reader: _Reader, e: alias_review.Evidence, entity: str) -> bool:
        """A conflicting column alias is its table's own two values, or names what a steward's alias
        stands for, shown where the entity's aliases are; any other evidence names a hub row, beside the text it was found in or the name a table holds."""
        reads, allowed = reader.reads, reader.allowed
        if e.domain_id is None:  # a name found in text, seen in no domain
            return reads.hub_names(entity) and reads_found(reads, e.alias)
        if allowed is not None and e.domain_id not in allowed:
            return False
        assert e.table_name is not None  # evidence seen in a domain names its table
        if e.kind == alias_review.COLUMN:
            return reads.table(entity, e.domain_id, e.table_name, ALIASED) and (
                not e.stewards or reads.aliases(entity)
            )
        return reads.table(entity, e.domain_id, e.table_name, NAMED) and reads.hub_names(entity)

    def shows(e: alias_review.Evidence, entity: str) -> bool:
        """Whether one of the readers, alone, may be shown ``e``."""
        for reader in readers:
            if admits(reader, e, entity):
                reader.showed = True
                return True
        return False

    out: list[dict] = []
    hidden = 0
    for _term_id, entity in listed:
        texts = [v for v in found if v["entity"] in against.get(entity.name, ())]
        evidence = await _entity_tables.alias_evidence(
            entity, sorted(fed.get(entity.name, set())), texts
        )
        # A column alias's agreement is a share of the statements shown, never of those withheld.
        reached = alias_review.agreed([e for e in evidence if shows(e, entity.name)])
        shown = alias_review.suggestions(entity, reached)
        hidden += len(alias_review.suggestions(entity, evidence)) - len(shown)
        out.extend(shown)
    for reader in readers:
        if reader.showed:
            await reader.reads.approved("ENTITY ALIAS SUGGESTIONS")
    out.sort(key=lambda s: (-s["score"], s["entity"], s["alias"]))
    return {"can_decide": True, "suggestions": out, "hidden_count": hidden}


def _items(body: Any, fields: tuple[str, ...]) -> list[dict[str, str]]:
    """A decision's items, each naming ``fields``; none, or one missing a field, is refused."""
    given = body.get("items") if isinstance(body, dict) else None
    if (
        not isinstance(given, list)
        or not given
        or not all(isinstance(i, dict) and all(i.get(f) for f in fields) for i in given)
    ):
        raise ApiError(
            400,
            "entity.bad_alias_decision",
            f"A decision lists the names it decides, each with its {', '.join(fields)}",
            fields=", ".join(fields),
        )
    return [{f: str(i[f]) for f in fields} for i in given]


def _by(request: Request) -> str | None:
    return getattr(getattr(request.state, "identity", None), "user_id", None)


def _refresh(names: set[str]) -> None:
    from provisa.api._entity_tables import refresh_in_background

    refresh_in_background(names)


@router.post("/accept")
async def accept(request: Request) -> dict:
    """Make each name of ``items`` ({entity, alias, canonical}) its entity's steward alias: all of
    them, or none when one is refused. A name accepted as an alias can not be the canonical name
    of another accepted with it."""
    _require_steward(request)
    items = _items(await request.json(), ("entity", "alias", "canonical"))
    pool = await _pool()
    async with pool.acquire() as conn:
        c = cast("Connection", conn)
        try:
            async with c.transaction():
                for i in items:
                    await store.add_alias(
                        c, i["entity"], i["alias"], canonical=i["canonical"], by=_by(request)
                    )
                await store.refuse_chained(c, items)
        except EntityRefused as exc:
            raise await _refused_to(request, c, exc) from exc
    _refresh({i["entity"] for i in items})
    return {"accepted": len(items)}


@router.post("/decline")
async def decline(request: Request) -> dict:
    """Make each name of ``items`` ({entity, alias}) a negative alias of its entity, for
    ``reason``: all of them, or none when one is refused."""
    _require_steward(request)
    body = await request.json()
    items = _items(body, ("entity", "alias"))
    pool = await _pool()
    async with pool.acquire() as conn:
        c = cast("Connection", conn)
        try:
            async with c.transaction():
                for i in items:
                    await store.add_negative_alias(
                        c,
                        i["entity"],
                        i["alias"],
                        reason=str(body.get("reason") or ""),
                        by=_by(request),
                    )
        except EntityRefused as exc:
            raise _refused(exc) from exc
    _refresh({i["entity"] for i in items})
    return {"declined": len(items)}
