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

The kind is suggested from the relationship's cardinality (REQ-2371, amended 2026-12-01,
discovery proposes kind by cardinality). A referencing column that is unique (a one-to-one
relationship, or a many-to-one whose referencing column alone is its table's primary key, or is
an alternate key) names the same thing in two places, an identity. A referencing column that
repeats (many-to-one, one-to-many, or a column of a composite key) relates different things, an
association, and so does a relationship to its own table (a self-reference such as parent_id)
and every junction-backed relationship. A steward confirms or changes the suggestion. One rule,
here, for every path that creates a relationship (discovery among them: its measured cardinality
is the relationship's), the startup suggestion for a plane laid out before the kind existed, and
the reader the entity build calls (:func:`relationships_of_kind`)."""

from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy import select, update

from provisa.core.models import Cardinality, RelationKind
from provisa.core.schema_org import relationships, table_columns

if TYPE_CHECKING:
    from provisa.core.database import Connection


def kind_of_shape(
    *,
    self_reference: bool,
    junction: bool,
    cardinality: Cardinality,
    referencing_unique: bool,
) -> RelationKind:
    """The kind a relationship of this shape is suggested."""
    if self_reference or junction:
        return RelationKind.association
    if cardinality is Cardinality.one_to_one:
        return RelationKind.identity
    if cardinality is Cardinality.many_to_one and referencing_unique:
        return RelationKind.identity
    return RelationKind.association


async def _unique(conn: "Connection", table_id: int, column: str | None) -> bool:
    """Whether ``column`` alone identifies a row of ``table_id``: its alternate key, or its
    primary key when no other column is part of it (a column of a composite key repeats)."""
    if column is None:
        return False
    keys = (
        await conn.execute_core(
            select(
                table_columns.c.column_name,
                table_columns.c.is_primary_key,
                table_columns.c.is_alternate_key,
            ).where(
                table_columns.c.table_id == table_id,
                table_columns.c.is_primary_key | table_columns.c.is_alternate_key,
            )
        )
    ).fetchall()
    primary = [k.column_name for k in keys if k.is_primary_key]
    alternate = {k.column_name for k in keys if k.is_alternate_key}
    return column in alternate or primary == [column]


async def suggested_kind(
    conn: "Connection",
    *,
    source_table_id: int,
    source_column: str | None,
    target_table_id: int | None,
    cardinality: Cardinality | str,
    junction: bool,
) -> RelationKind:
    """The kind suggested for a relationship from ``source_column`` of ``source_table_id`` (the
    referencing side) to ``target_table_id`` (None for a function target)."""
    return kind_of_shape(
        self_reference=source_table_id == target_table_id,
        junction=junction,
        cardinality=Cardinality(cardinality),
        referencing_unique=await _unique(conn, source_table_id, source_column),
    )


async def relationships_of_kind(conn: "Connection", kind: RelationKind) -> list[dict]:
    """Every relationship in service of ``kind``, confirmed or suggested, by id: entity
    resolution reads the identity ones to resolve and offers the association ones as edges."""
    rows = await conn.execute_core(
        select(relationships)
        .where(relationships.c.relation_kind == kind.value, relationships.c.retired.is_(False))
        .order_by(relationships.c.id)
    )
    return [dict(r._mapping) for r in rows.fetchall()]


async def suggest_unstated(conn: "Connection") -> None:
    """Give every relationship without a kind the suggested one, unconfirmed: the rule a new
    relationship gets (:func:`suggested_kind`). REQ-2371 (maintainer 2026-12-01): a control plane
    laid out before the kind existed has ``relation_kind`` added to its relationships table as a
    nullable column (``db.add_missing_columns``), and its layout gives each of those rows its
    suggestion at startup, so no reader sees a relationship without a kind. A stored kind,
    suggested or confirmed, is never recomputed."""
    unstated = (
        await conn.execute_core(
            select(
                relationships.c.id,
                relationships.c.source_table_id,
                relationships.c.source_column,
                relationships.c.target_table_id,
                relationships.c.cardinality,
                relationships.c.via_table_id,
            ).where(relationships.c.relation_kind.is_(None))
        )
    ).fetchall()
    for row in unstated:
        kind = await suggested_kind(
            conn,
            source_table_id=row.source_table_id,
            source_column=row.source_column,
            target_table_id=row.target_table_id,
            cardinality=row.cardinality,
            junction=row.via_table_id is not None,
        )
        await conn.execute_core(
            update(relationships)
            .where(relationships.c.id == row.id)
            .values(relation_kind=kind.value, relation_kind_confirmed=False)
        )
