# Copyright (c) 2026 Kenneth Stott
# Canary: 8b3e5c17-2d64-4a9f-a0b1-73f29c6e4d08
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2281 (amended 2026-11-30): the entity graph's model store -- the edges stewards excluded.
The closed list of relationship types is retired (rule 11, amended 2026-12-03).

Edges follow from relationship kinds (amended 2026-12-01, :mod:`provisa.entities.edge_derivation`);
each source domain's edge table is built from them on the serving engine
(:mod:`provisa.entities.graph`)."""

# Requirements: REQ-2281

from __future__ import annotations

from datetime import datetime, timezone
from typing import TYPE_CHECKING

from sqlalchemy import select, update

from provisa.core.schema_org import entity_edge_exclusions
from provisa.entities.graph import EdgeExclusion
from provisa.entities.model import EntityRefused

if TYPE_CHECKING:
    from provisa.core.database import Connection


def _now() -> datetime:
    return datetime.now(timezone.utc)


# -- exclusions ---------------------------------------------------------------------------------


def _reason(reason: str | None) -> str:
    if reason is None or not reason.strip():
        raise EntityRefused("A reason is required", "entity.reason_required")
    return reason.strip()


async def exclude_edge(
    conn: "Connection",
    edge_type: str,
    from_key: str,
    to_key: str,
    *,
    domain_id: str | None,
    reason: str,
    by: str | None,
) -> int:
    """Exclude the edge of ``edge_type`` from ``from_key`` to ``to_key`` (in domain
    ``domain_id``'s edge table, or with None in every domain's). Returns the exclusion's id."""
    from provisa.entities.edge_derivation import in_force

    if edge_type not in {t.name for t in await in_force(conn)}:
        raise EntityRefused(
            f"No relationship type {edge_type!r}", "entity.edge_type_not_found", name=edge_type
        )
    return await conn.insert_returning(
        entity_edge_exclusions,
        {
            "edge_type": edge_type,
            "from_key": from_key,
            "to_key": to_key,
            "domain_id": domain_id,
            "reason": _reason(reason),
            "excluded_by": by,
            "excluded_at": _now(),
        },
        returning="id",
    )


async def reverse_edge_exclusion(
    conn: "Connection", exclusion_id: int, *, reason: str, by: str | None
) -> bool:
    """Reverse an active edge exclusion; the row is kept with the reversal recorded."""
    result = await conn.execute_core(
        update(entity_edge_exclusions)
        .where(
            (entity_edge_exclusions.c.id == exclusion_id)
            & (entity_edge_exclusions.c.reversed.is_(False))
        )
        .values(reversed=True, reversal_reason=_reason(reason), reversed_by=by, reversed_at=_now())
    )
    return (result.rowcount or 0) > 0


async def edge_exclusions(conn: "Connection") -> list[dict]:
    """Every edge exclusion, reversed ones included, oldest first."""
    rows = (
        await conn.execute_core(
            select(entity_edge_exclusions).order_by(entity_edge_exclusions.c.id)
        )
    ).fetchall()
    return [dict(r._mapping) for r in rows]


async def active_edge_exclusions(conn: "Connection") -> list[EdgeExclusion]:
    return [
        EdgeExclusion(e["edge_type"], e["from_key"], e["to_key"], e["domain_id"])
        for e in await edge_exclusions(conn)
        if not e["reversed"]
    ]
