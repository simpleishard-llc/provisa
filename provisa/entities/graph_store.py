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
relationship types, the declarations that tables state edges, and the edges stewards excluded.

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
    table_columns,
)
from provisa.entities.graph import EdgeExclusion, EdgeType, check_type, typings
from provisa.entities.model import EntityRefused
from provisa.security.masking import is_text_type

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


def _declaration_select():
    return select(
        entity_edge_declarations,
        registered_tables.c.table_name,
        registered_tables.c.source_id,
        registered_tables.c.schema_name,
        registered_tables.c.domain_id,
    ).join(registered_tables, entity_edge_declarations.c.table_id == registered_tables.c.id)


async def list_declarations(conn: "Connection") -> list[dict]:
    """Every declaration, with its table's registered name, source, schema and domain."""
    rows = (
        await conn.execute_core(
            _declaration_select().order_by(
                registered_tables.c.domain_id, entity_edge_declarations.c.id
            )
        )
    ).fetchall()
    return [dict(r._mapping) for r in rows]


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


async def check_declaration(conn: "Connection", payload: dict) -> None:
    """Refuse declaration ``payload`` by name: a table not registered, a column it does not have,
    an entity column (from or to) that is not a varchar, or a typing the list refuses."""
    table_id = int(payload["table_id"])
    known = (
        await conn.execute_core(
            select(registered_tables.c.table_name).where(registered_tables.c.id == table_id)
        )
    ).fetchone()
    if known is None:
        raise EntityRefused(
            f"No registered table {table_id}", "entity.edge_table_not_found", tableId=table_id
        )
    columns = await _column_types(conn, table_id)
    named = [
        payload.get(k)
        for k in (
            "from_column",
            "to_column",
            "kind_column",
            "valid_from_column",
            "valid_to_column",
        )
    ]
    for column in named:
        if column is not None and column not in columns:
            raise EntityRefused(
                f"Table {known.table_name!r} has no column {column!r}",
                "entity.edge_column_not_found",
                table=known.table_name,
                column=column,
            )
    for key in ("from_column", "to_column"):
        column = payload[key]
        data_type = columns[column]
        if data_type is None or not is_text_type(data_type):
            raise EntityRefused(
                f"Column {column!r} holds an entity's values, which are varchar; it is "
                f"{data_type or 'of no recorded type'}",
                "entity.tag_not_varchar",
                column=column,
                dataType=data_type,
            )
    typings(
        edge_type=payload.get("edge_type"),
        kind_column=payload.get("kind_column"),
        kind_map=payload.get("kind_map"),
        types=await list_types(conn),
    )


async def declare(conn: "Connection", payload: dict, *, by: str | None) -> int:
    """Record declaration ``payload`` (checked first). Returns its id."""
    await check_declaration(conn, payload)
    return await conn.insert_returning(
        entity_edge_declarations,
        {
            "table_id": int(payload["table_id"]),
            "from_column": payload["from_column"],
            "to_column": payload["to_column"],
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


async def declarable_tables(conn: "Connection", domains: frozenset[str] | None) -> list[dict]:
    """The registered tables of ``domains`` (None: every domain), each with its columns and their
    types: what a declaration may name."""
    stmt = select(
        registered_tables.c.id,
        registered_tables.c.domain_id,
        registered_tables.c.table_name,
    ).order_by(registered_tables.c.domain_id, registered_tables.c.table_name)
    if domains is not None:
        stmt = stmt.where(registered_tables.c.domain_id.in_(sorted(domains)))
    out = []
    for r in (await conn.execute_core(stmt)).fetchall():
        columns = await _column_types(conn, r.id)
        out.append(
            {
                "id": r.id,
                "domain_id": r.domain_id,
                "table_name": r.table_name,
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
