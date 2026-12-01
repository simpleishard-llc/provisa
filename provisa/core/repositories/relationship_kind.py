# Copyright (c) 2026 Kenneth Stott
# Canary: 6d2f9a41-8c37-4e1b-b5d0-3a7e9c14f286
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2371: every registered relationship has a kind, identity or association.

The kind is suggested from whether the referencing row is itself an instance of an entity: a row
grounded in the same class term as the referenced side (customers.sub to customers.id, two
customers), or in the term of an entity (an order that is itself an entity, to its customer),
relates two different things, an association. Otherwise the referencing column only names the
thing the referenced column names (billing.customer_id naming crm.customers.id's customer), an
identity. A steward confirms or changes the suggestion; discovered key matches default to
identity. One rule, here, for every path that creates a relationship, and the reader the entity
build calls (:func:`relationships_of_kind`)."""

from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy import select

from provisa.core.models import RelationKind
from provisa.core.schema_org import entities, registered_tables, relationships

if TYPE_CHECKING:
    from provisa.core.database import Connection


async def _class_term(conn: "Connection", table_id: int) -> int | None:
    return (
        await conn.execute_core(
            select(registered_tables.c.class_term_id).where(registered_tables.c.id == table_id)
        )
    ).scalar_one()


async def suggested_kind(
    conn: "Connection", source_table_id: int, target_table_id: int | None
) -> RelationKind:
    """The kind suggested for a relationship from ``source_table_id`` (the referencing table) to
    ``target_table_id`` (None for a function target)."""
    term = await _class_term(conn, source_table_id)
    if term is None:
        return RelationKind.identity
    if target_table_id is not None and term == await _class_term(conn, target_table_id):
        return RelationKind.association
    entity = (
        await conn.execute_core(
            select(entities.c.name).where(entities.c.term_id == term, entities.c.retired.is_(False))
        )
    ).first()
    return RelationKind.association if entity is not None else RelationKind.identity


async def relationships_of_kind(conn: "Connection", kind: RelationKind) -> list[dict]:
    """Every relationship in service of ``kind``, confirmed or suggested, by id: entity
    resolution reads the identity ones to resolve and offers the association ones as edges."""
    rows = await conn.execute_core(
        select(relationships)
        .where(relationships.c.relation_kind == kind.value, relationships.c.retired.is_(False))
        .order_by(relationships.c.id)
    )
    return [dict(r._mapping) for r in rows.fetchall()]
