# Copyright (c) 2026 Kenneth Stott
# Canary: 5d0a6e83-b7c4-4f19-8e22-91f6c3d7a05b
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2281 (amended 2026-12-03, BULK ACCEPT): accepting the suggested term edge of many uncovered
table relationships in one action, after a preview of every mapping it makes, and undoing it in one
(:mod:`provisa.core.term_edge_change_sets`).

Each mapping confirms a term edge, so it takes what confirming one takes: ``glossary_rw``, and the
right to curate the edge's from term. A relationship whose tables the caller does not read is not
accepted by that caller: it is answered with those having no suggestion."""

# Requirements: REQ-2281

from __future__ import annotations

from typing import TYPE_CHECKING, Any, cast

from fastapi import APIRouter, Request

from provisa.api.admin import glossary_router as glossary_api
from provisa.api.errors import ApiError
from provisa.core import term_edge_change_sets as change_sets

if TYPE_CHECKING:
    from provisa.core.database import Connection

router = APIRouter(prefix="/admin/glossary/edge-sets", tags=["admin", "glossary"])

_STATUS = {
    "glossary.edge_set_changed": 409,
    "glossary.edge_set_undone": 409,
    "glossary.edge_set_not_found": 404,
}


def _refused(exc: change_sets.ChangeSetRefused) -> ApiError:
    return ApiError(_STATUS.get(exc.code, 400), exc.code, str(exc))


async def _mappings(
    conn: "Connection", request: Request, asked: list[str]
) -> tuple[list[change_sets.Mapping], list[str], dict[int, str]]:
    """What accepting ``asked`` makes for this caller, those with no suggestion, and the terms'
    names."""
    from provisa.api.admin.relationship_checks_router import readable_ids
    from provisa.core import relationship_consistency as rc

    model = await rc.load_model(conn)
    readable = readable_ids(request, model)
    found, left = change_sets.preview(model, [r for r in asked if r in readable])
    unread = [r for r in asked if r not in readable]
    return found, sorted([*left, *unread]), await rc.term_names(conn)


@router.post("/preview")
async def preview(request: Request) -> dict:
    """Every mapping accepting ``relationships`` would make, making none: each term edge, the
    relationships it covers and whether the caller may curate it; and those with no suggestion."""
    glossary_api._require_glossary_rw(request)
    glossary_api.require_active_org_id(request)
    asked = [str(r) for r in (await request.json())["relationships"]]
    async with (await glossary_api._pool()).acquire() as acquired:
        conn = cast("Connection", acquired)
        found, left, names = await _mappings(conn, request, asked)
        mappings: list[dict[str, Any]] = []
        for m in found:
            a, b, rel_type = m.edge
            refusal = await glossary_api._curation_refusal(conn, a, request)
            mappings.append(
                {
                    "from_term_id": a,
                    "from_name": names[a],
                    "to_term_id": b,
                    "to_name": names[b],
                    "rel_type": rel_type,
                    "relationships": list(m.relationships),
                    "refused": None if refusal is None else refusal.detail,
                }
            )
    return {"mappings": mappings, "without_suggestion": left}


@router.post("")
async def accept(request: Request) -> dict:
    """Accept the suggestions of ``relationships`` as previewed (``edges``: each from term, to term
    and type): one change set, all of it or none."""
    glossary_api._require_glossary_rw(request)
    org_id = glossary_api.require_active_org_id(request)
    body = await request.json()
    previewed = {
        (int(e["from_term_id"]), int(e["to_term_id"]), str(e["rel_type"])) for e in body["edges"]
    }
    async with (await glossary_api._pool()).acquire() as acquired:
        conn = cast("Connection", acquired)
        found, _left, _names = await _mappings(
            conn, request, [str(r) for r in body["relationships"]]
        )
        for m in found:
            await glossary_api._require_term_curatable(conn, m.edge[0], request)
        async with conn.transaction():
            try:
                change_set = await change_sets.accept(
                    conn, found, previewed, by=glossary_api._caller_id(request)
                )
            except change_sets.ChangeSetRefused as exc:
                raise _refused(exc) from exc
    await glossary_api._notify(org_id, "ontology edges accepted in bulk")
    return {"id": change_set, "accepted": len(found)}


@router.get("/latest")
async def latest(request: Request) -> dict:
    """The latest bulk accept that can be undone (None: none)."""
    glossary_api._require_glossary_rw(request)
    glossary_api.require_active_org_id(request)
    async with (await glossary_api._pool()).acquire() as acquired:
        return {"change_set": await change_sets.latest(cast("Connection", acquired))}


@router.post("/{change_set_id}/undo")
async def undo(request: Request, change_set_id: int) -> dict:
    """Undo a bulk accept in one action: every mapping it made is restored, or none is."""
    glossary_api._require_glossary_rw(request)
    org_id = glossary_api.require_active_org_id(request)
    async with (await glossary_api._pool()).acquire() as acquired:
        conn = cast("Connection", acquired)
        async with conn.transaction():
            try:
                restored = await change_sets.undo(
                    conn, change_set_id, by=glossary_api._caller_id(request)
                )
            except change_sets.ChangeSetRefused as exc:
                raise _refused(exc) from exc
            for a, _b, _type in restored:
                await glossary_api._require_term_curatable(conn, a, request)
    await glossary_api._notify(org_id, "ontology bulk accept undone")
    return {"id": change_set_id, "restored": len(restored)}
