# Copyright (c) 2026 Kenneth Stott
# Canary: 8b3e5c17-2d64-4a9f-a0b1-73f29c6e4d08
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2281 (amended 2026-11-30): the entity graph's model store -- the closed list of
relationship types and the edges stewards excluded.

Edges follow from relationship kinds (amended 2026-12-01, :mod:`provisa.entities.edge_derivation`);
each source domain's edge table is built from them on the serving engine
(:mod:`provisa.entities.graph`)."""

# Requirements: REQ-2281

from __future__ import annotations

from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any

from sqlalchemy import delete, select, update

from provisa.core.schema_org import entities, entity_edge_exclusions, entity_edge_types
from provisa.entities.graph import EdgeExclusion, EdgeType, check_type
from provisa.entities.model import EntityRefused

if TYPE_CHECKING:
    from provisa.core.database import Connection


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _type_of(row: Any) -> EdgeType:
    return EdgeType(
        name=row.name,
        from_entity=row.from_entity,
        to_entity=row.to_entity,
        inverse_name=row.inverse_name,
        hierarchical=row.hierarchical,
        transitive=row.transitive,
        description=row.description,
    )


async def list_types(conn: "Connection") -> list[EdgeType]:
    """The closed list of relationship types, by name."""
    rows = (
        await conn.execute_core(select(entity_edge_types).order_by(entity_edge_types.c.name))
    ).fetchall()
    return [_type_of(r) for r in rows]


async def create_type(conn: "Connection", new: EdgeType, *, by: str | None) -> str:
    """Add ``new`` to the list; refused by name when the type rules refuse it."""
    names = (
        await conn.execute_core(select(entities.c.name).where(entities.c.retired.is_(False)))
    ).fetchall()
    check_type(new, await list_types(conn), [r.name for r in names])
    await conn.execute_core(
        entity_edge_types.insert().values(
            name=new.name,
            from_entity=new.from_entity,
            to_entity=new.to_entity,
            inverse_name=new.inverse_name,
            hierarchical=new.hierarchical,
            transitive=new.transitive,
            description=new.description,
            created_by=by,
            created_at=_now(),
        )
    )
    return new.name


async def remove_type(conn: "Connection", name: str) -> None:
    """Take type ``name`` off the list: refused while a relationship's edges carry it."""
    from provisa.entities.edge_derivation import stating_relationships

    listed = {t.name: t for t in await list_types(conn)}
    if name not in listed:
        raise EntityRefused(
            f"No relationship type {name!r}", "entity.edge_type_not_found", name=name
        )
    t = listed[name]
    for d in await stating_relationships(conn):
        if d["edge_type"] in (t.name, t.inverse_name):
            raise EntityRefused(
                f"Relationship type {name!r} types the edges of relationship "
                f"{d['relationship_id']!r} of table {d['table_name']!r}",
                "entity.edge_type_in_use",
                name=name,
                relationship=d["relationship_id"],
            )
    async with conn.transaction():
        await conn.execute_core(
            delete(entity_edge_exclusions).where(entity_edge_exclusions.c.edge_type == name)
        )
        await conn.execute_core(delete(entity_edge_types).where(entity_edge_types.c.name == name))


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
    if edge_type not in {t.name for t in await list_types(conn)}:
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
