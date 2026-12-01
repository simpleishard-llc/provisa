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
relationship types, the declarations that registered relationships state edges (amended
2026-12-01), and the edges stewards excluded.

The control plane holds what was declared; each source domain's edge table is built from it on the
serving engine (:mod:`provisa.entities.graph`)."""

# Requirements: REQ-2281

from __future__ import annotations

from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any

from sqlalchemy import delete, select, update

from provisa.core.schema_org import (
    entities,
    entity_edge_declarations,
    entity_edge_exclusions,
    entity_edge_types,
    registered_tables,
    relationships,
    table_columns,
)
from provisa.entities.graph import EdgeExclusion, EdgeType, check_type, typings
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
    """Take type ``name`` off the list: refused while a declaration states it."""
    listed = {t.name: t for t in await list_types(conn)}
    if name not in listed:
        raise EntityRefused(
            f"No relationship type {name!r}", "entity.edge_type_not_found", name=name
        )
    for d in await list_declarations(conn):
        if name in _named_types(d, listed):
            raise EntityRefused(
                f"Relationship type {name!r} is stated by declaration {d['id']} of table "
                f"{d['table_name']!r}",
                "entity.edge_type_in_use",
                name=name,
                declaration=d["id"],
            )
    async with conn.transaction():
        await conn.execute_core(
            delete(entity_edge_exclusions).where(entity_edge_exclusions.c.edge_type == name)
        )
        await conn.execute_core(delete(entity_edge_types).where(entity_edge_types.c.name == name))


def _named_types(declaration: dict, listed: dict[str, EdgeType]) -> set[str]:
    """The type names (never inverse names) declaration ``declaration`` states."""
    by_any = {**{t.inverse_name: t.name for t in listed.values()}, **{n: n for n in listed}}
    named = (
        [declaration["edge_type"]]
        if declaration["edge_type"] is not None
        else list((declaration["kind_map"] or {}).values())
    )
    return {by_any[n] for n in named if n in by_any}


# -- declarations -------------------------------------------------------------------------------

#: The fields a declaration is made of.
DECLARATION_FIELDS = (
    "relationship_id",
    "edge_type",
    "kind_column",
    "kind_map",
    "valid_from_column",
    "valid_to_column",
)


def _declaration_select():
    source = registered_tables.alias("source_table")
    target = registered_tables.alias("target_table")
    return (
        select(
            entity_edge_declarations,
            relationships.c.source_table_id.label("table_id"),
            relationships.c.source_column,
            relationships.c.target_table_id,
            relationships.c.target_column,
            source.c.table_name,
            source.c.source_id,
            source.c.schema_name,
            source.c.domain_id,
            target.c.table_name.label("target_table_name"),
        )
        .join(relationships, entity_edge_declarations.c.relationship_id == relationships.c.id)
        .join(source, relationships.c.source_table_id == source.c.id)
        .outerjoin(target, relationships.c.target_table_id == target.c.id)
    )


async def list_declarations(conn: "Connection") -> list[dict]:
    """Every declaration, with its relationship's source table (id, registered name, source,
    schema and domain), foreign key column, and referenced table and column."""
    rows = (await conn.execute_core(_declaration_select())).fetchall()
    return sorted((dict(r._mapping) for r in rows), key=lambda d: (d["domain_id"], d["id"]))


async def get_declaration(conn: "Connection", declaration_id: int) -> dict | None:
    row = (
        await conn.execute_core(
            _declaration_select().where(entity_edge_declarations.c.id == declaration_id)
        )
    ).fetchone()
    return None if row is None else dict(row._mapping)


async def _column_types(conn: "Connection", table_id: int) -> dict[str, str | None]:
    rows = (
        await conn.execute_core(
            select(table_columns.c.column_name, table_columns.c.data_type).where(
                table_columns.c.table_id == table_id
            )
        )
    ).fetchall()
    return {r.column_name: r.data_type for r in rows}


async def _relationship(conn: "Connection", relationship_id: str) -> Any:
    row = (
        await conn.execute_core(
            select(
                relationships.c.id,
                relationships.c.source_table_id,
                relationships.c.source_column,
                relationships.c.target_table_id,
                relationships.c.target_column,
                registered_tables.c.table_name,
            )
            .join(registered_tables, relationships.c.source_table_id == registered_tables.c.id)
            .where(relationships.c.id == relationship_id)
        )
    ).fetchone()
    if row is None or row.target_table_id is None or row.target_column is None:
        raise EntityRefused(
            f"No registered relationship {relationship_id!r} from a column to a column",
            "entity.edge_relationship_not_found",
            relationship=relationship_id,
        )
    return row


def _sources_of(sources: list[dict], entity: str, table_id: int) -> list[dict]:
    return [s for s in sources if s["entity"] == entity and s["table_id"] == table_id]


async def check_declaration(conn: "Connection", payload: dict) -> None:
    """Refuse declaration ``payload`` by name: a relationship not registered or not between two
    columns, a kind or validity column its source table does not have, a typing the list refuses,
    a source table no grounding of the row's entity is in, or a referenced column that is not a
    name, identifier or surrogate grounding of the other end's entity."""
    from provisa.entities.groundings import entity_sources

    rel = await _relationship(conn, str(payload.get("relationship_id")))
    columns = await _column_types(conn, rel.source_table_id)
    for key in ("kind_column", "valid_from_column", "valid_to_column"):
        column = payload.get(key)
        if column is not None and column not in columns:
            raise EntityRefused(
                f"Table {rel.table_name!r} has no column {column!r}",
                "entity.edge_column_not_found",
                table=rel.table_name,
                column=column,
            )
    typed = typings(
        edge_type=payload.get("edge_type"),
        kind_column=payload.get("kind_column"),
        kind_map=payload.get("kind_map"),
        types=await list_types(conn),
    )
    row_entity, end_entity = typed[0].from_column_entity, typed[0].to_column_entity
    sources = await entity_sources(conn)
    if not [
        s for s in _sources_of(sources, row_entity, rel.source_table_id) if s["role"] != "attribute"
    ]:
        raise EntityRefused(
            f"Table {rel.table_name!r} is no source of entity {row_entity!r}: its rows cannot "
            "be one end of an edge",
            "entity.edge_rows_not_source",
            table=rel.table_name,
            entity=row_entity,
        )
    end = [
        s
        for s in _sources_of(sources, end_entity, rel.target_table_id)
        if s["column_name"] == rel.target_column and s["role"] != "attribute"
    ]
    if not end:
        raise EntityRefused(
            f"Column {rel.target_column!r} is no name, identifier or surrogate grounding of "
            f"entity {end_entity!r}",
            "entity.edge_end_not_grounded",
            column=rel.target_column,
            entity=end_entity,
        )


async def declare(conn: "Connection", payload: dict, *, by: str | None) -> int:
    """Record declaration ``payload`` (checked first). Returns its id."""
    await check_declaration(conn, payload)
    return await conn.insert_returning(
        entity_edge_declarations,
        {
            "relationship_id": str(payload["relationship_id"]),
            "edge_type": payload.get("edge_type"),
            "kind_column": payload.get("kind_column"),
            "kind_map": payload.get("kind_map"),
            "valid_from_column": payload.get("valid_from_column"),
            "valid_to_column": payload.get("valid_to_column"),
            "declared_by": by,
            "declared_at": _now(),
        },
        returning="id",
    )


async def withdraw(conn: "Connection", declaration_id: int) -> bool:
    """Withdraw a declaration: the next refresh writes none of its edges."""
    result = await conn.execute_core(
        delete(entity_edge_declarations).where(entity_edge_declarations.c.id == declaration_id)
    )
    return (result.rowcount or 0) > 0


async def declarable_relationships(
    conn: "Connection", domains: frozenset[str] | None
) -> list[dict]:
    """The registered relationships between two columns whose source table is in ``domains``
    (None: every domain), each with its source table's columns: what a declaration may name."""
    source = registered_tables.alias("source_table")
    target = registered_tables.alias("target_table")
    stmt = (
        select(
            relationships.c.id,
            relationships.c.source_table_id,
            relationships.c.source_column,
            relationships.c.target_table_id,
            relationships.c.target_column,
            source.c.domain_id,
            source.c.table_name,
            target.c.table_name.label("target_table_name"),
        )
        .join(source, relationships.c.source_table_id == source.c.id)
        .join(target, relationships.c.target_table_id == target.c.id)
        .where(relationships.c.target_column.is_not(None))
        .order_by(source.c.domain_id, relationships.c.id)
    )
    if domains is not None:
        stmt = stmt.where(source.c.domain_id.in_(sorted(domains)))
    out = []
    for r in (await conn.execute_core(stmt)).fetchall():
        columns = await _column_types(conn, r.source_table_id)
        out.append(
            {
                "id": r.id,
                "domain_id": r.domain_id,
                "table_id": r.source_table_id,
                "table_name": r.table_name,
                "source_column": r.source_column,
                "target_table_id": r.target_table_id,
                "target_table_name": r.target_table_name,
                "target_column": r.target_column,
                "columns": [
                    {"name": name, "data_type": data_type}
                    for name, data_type in sorted(columns.items())
                ],
            }
        )
    return out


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
