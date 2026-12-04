# Copyright (c) 2026 SimpleIsHard LLC
# Canary: 8b2d7e40-1f63-4c9a-a5e8-62c3f09d1b47
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2371 (amended 2026-12-03): the suspicious relationships, for Context Health.

``GET /admin/relationships/suspicious`` lists each Cypher name whose relationships disagree on
kind, and runs each lookup's and hierarchy's data checks (:mod:`provisa.core.relationship_checks`)
through the governed pipeline as the caller's role, so a check reads only what the caller reads.
A check over a table or column the caller does not read is not run, and counted. It also gives the
latest scheduled run's counts (``provisa.scheduler.relationship_checks``). Gated on
``table_registration``, the right a relationship's kind is changed with.
"""

# Requirements: REQ-2371

from __future__ import annotations

from typing import TYPE_CHECKING, Any, cast

from fastapi import APIRouter, Request

from provisa.api.admin._guards import require_active_org_id
from provisa.api.admin._platform_guard import _require_right
from provisa.security.rights import Capability

if TYPE_CHECKING:
    from provisa.core.database import Connection
    from provisa.core.relationship_checks import Check, End, Suspicious

router = APIRouter(prefix="/admin/relationships", tags=["admin", "relationships"])


def _published(
    state: Any, role: str, check: "Check"
) -> tuple[dict[int, str], dict["End", str]] | None:
    """Each table ``check`` reads by its quoted published name and each end's published column,
    as ``role`` reads them; None when ``role`` does not read one of them."""
    from provisa.discovery.gather import _published_as

    relations: dict[int, str] = {}
    columns: dict[End, str] = {}
    for end in check.ends:
        published = _published_as(state, role, end.table_id)
        if published is None or end.column not in published[1]:
            return None
        relations[end.table_id], exposed = published
        columns[end] = exposed[end.column]
    return relations, columns


async def _rows(sql: str, role: str) -> list[tuple]:
    from provisa.pgwire._pipeline import _govern_and_route
    from provisa.profiler import run as profiler

    return (await profiler._execute(await _govern_and_route(sql, role)))[1]


async def run_checks(state: Any, role: str) -> tuple[list["Suspicious"], int]:
    """Every check, as ``role`` reads: the names disagreeing on kind, and what each lookup's and
    hierarchy's data checks find through the governed pipeline; with the number of data checks not
    run for want of a read right. Context Health's read and the scheduled run both run this."""
    from provisa.core import relationship_checks as checks

    assert state.model_db is not None
    async with state.model_db.acquire() as conn:
        _conn = cast("Connection", conn)
        found = checks.name_kind_disagreements(await checks.served_names(_conn))
        planned = [c for rel in await checks.checked_relationships(_conn) for c in checks.plan(rel)]
    unread = 0
    for check in planned:
        published = _published(state, role, check)
        if published is None:
            unread += 1
            continue
        finding = checks.findings(check, await _rows(checks.statement(check, *published), role))
        if finding is not None:
            found.append(finding)
    return found, unread


@router.get("/suspicious")
async def suspicious(request: Request) -> dict:
    """The suspicious relationships: names disagreeing on kind, and what each lookup's and
    hierarchy's data checks find, with the number of checks not run for want of a read right; and
    the latest scheduled run's counts (``scheduled``, None before the first)."""
    from provisa.api.app import state
    from provisa.core import relationship_checks as checks

    _require_right(request, Capability.TABLE_REGISTRATION.value)
    require_active_org_id(request)
    found, unread = await run_checks(state, request.state.role)
    assert state.model_db is not None
    async with state.model_db.acquire() as conn:
        scheduled = await checks.latest_run(cast("Connection", conn))
    if scheduled is not None:
        scheduled = {**scheduled, "ran_at": scheduled["ran_at"].isoformat()}
    return {"suspicious": [f.as_dict() for f in found], "unread": unread, "scheduled": scheduled}
