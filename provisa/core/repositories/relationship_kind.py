# Copyright (c) 2026 Kenneth Stott
# Canary: 6d2f9a41-8c37-4e1b-b5d0-3a7e9c14f286
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2371: every registered relationship has a kind, identity, lookup, hierarchical or related.

The kind is suggested from the relationship's shape (REQ-2371, amended 2026-12-01, discovery
proposes kind by cardinality; amended 2026-12-03, a third kind lookup and four kinds for
inference). A referencing column that is unique (a one-to-one relationship, or a many-to-one whose
referencing column alone is its table's primary key, or is an alternate key) names the same thing
in two places, an identity. A many-to-one onto the key of a small code and label table that many
tables reference (:func:`_lookup_target`) is a lookup. Every other shape relates different things
and is suggested related, a relationship to its own table (a self-reference such as parent_id) and
every junction-backed relationship among them; hierarchical is a steward's statement, never
suggested. A relationship registered under a Cypher name already in use starts with that name's
kind instead (amended 2026-12-03, relationships sharing a name agree on kind: :func:`name_kind`).
A steward confirms or changes the suggestion. One rule, here, for every path that creates a
relationship (discovery among them: its measured cardinality is the relationship's), the startup
suggestion for a plane laid out before the kind existed, and the reader the entity build calls
(:func:`relationships_of_kind`)."""

from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy import select, update

from provisa.core.models import Cardinality, RelationKind, hierarchy_refused
from provisa.core.schema_org import relationships, table_columns

if TYPE_CHECKING:
    from provisa.core.database import Connection

#: REQ-2371 (amended 2026-12-03): a lookup's referenced table is small, a code and a label: at
#: most this many columns, its key among them.
LOOKUP_MAX_COLUMNS = 3
#: ... and many tables reference it: at least this many distinct tables, the one being suggested
#: counted.
LOOKUP_MIN_REFERENCING_TABLES = 2

_TEXT_TYPES = ("char", "text", "string", "clob")


def kind_of_shape(
    *,
    self_reference: bool,
    junction: bool,
    cardinality: Cardinality,
    referencing_unique: bool,
    lookup_target: bool,
    contained: bool = False,
) -> RelationKind:
    """The kind a relationship of this shape is suggested."""
    if self_reference or junction:
        return RelationKind.related
    if cardinality is Cardinality.one_to_one:
        return RelationKind.identity
    if cardinality is Cardinality.many_to_one and referencing_unique:
        return RelationKind.identity
    if cardinality is Cardinality.many_to_one and lookup_target:
        return RelationKind.lookup
    if contained:
        return RelationKind.hierarchical
    return RelationKind.related


async def identifies_row(conn: "Connection", table_id: int, column: str | None) -> bool:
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


async def _in_composite_key(conn: "Connection", table_id: int | None, column: str | None) -> bool:
    """Whether ``column`` is one of several columns making up the primary key of ``table_id``:
    its rows are identified within the row that ``column`` references, so that row contains them
    (REQ-2371, amended 2026-12-10)."""
    if table_id is None or column is None:
        return False
    primary = [
        r.column_name
        for r in (
            await conn.execute_core(
                select(table_columns.c.column_name).where(
                    table_columns.c.table_id == table_id,
                    table_columns.c.is_primary_key,
                )
            )
        ).fetchall()
    ]
    return len(primary) > 1 and column in primary


async def _lookup_target(
    conn: "Connection",
    *,
    source_table_id: int,
    target_table_id: int | None,
    target_column: str | None,
) -> bool:
    """Whether ``target_column`` of ``target_table_id`` is the key of a lookup table: a small
    table (at most :data:`LOOKUP_MAX_COLUMNS` columns) holding a label (a text column besides the
    key), referenced on that key from at least :data:`LOOKUP_MIN_REFERENCING_TABLES` distinct
    tables, ``source_table_id`` counted."""
    if target_table_id is None or target_column is None:
        return False
    if not await identifies_row(conn, target_table_id, target_column):
        return False
    columns = (
        await conn.execute_core(
            select(table_columns.c.column_name, table_columns.c.data_type).where(
                table_columns.c.table_id == target_table_id
            )
        )
    ).fetchall()
    if len(columns) > LOOKUP_MAX_COLUMNS:
        return False
    labelled = any(
        c.column_name != target_column
        and any(t in (c.data_type or "").lower() for t in _TEXT_TYPES)
        for c in columns
    )
    if not labelled:
        return False
    referencing = (
        select(relationships.c.source_table_id.label("table_id"))
        .where(
            relationships.c.retired.is_(False),
            relationships.c.target_table_id == target_table_id,
            relationships.c.target_column == target_column,
            relationships.c.cardinality == Cardinality.many_to_one.value,
        )
        .union(
            select(relationships.c.target_table_id.label("table_id")).where(
                relationships.c.retired.is_(False),
                relationships.c.source_table_id == target_table_id,
                relationships.c.source_column == target_column,
                relationships.c.cardinality == Cardinality.one_to_many.value,
            )
        )
    )
    tables = {r.table_id for r in (await conn.execute_core(referencing)).fetchall()}
    tables.add(source_table_id)
    tables.discard(target_table_id)
    return len(tables) >= LOOKUP_MIN_REFERENCING_TABLES


async def name_kind(
    conn: "Connection", cypher_type: str | None, relationship_id: str | None
) -> RelationKind | None:
    """REQ-2371 (amended 2026-12-03): the kind of the Cypher name ``cypher_type`` -- the one kind
    every other relationship served under it has -- or None when no other relationship is served
    under it, or those that are disagree (listed as suspicious by
    :func:`provisa.core.relationship_checks.name_kind_disagreements`, so there is no one kind to
    start with)."""
    if cypher_type is None:
        return None
    kinds = {
        r.relation_kind
        for r in (
            await conn.execute_core(
                select(relationships.c.relation_kind).where(
                    relationships.c.cypher_type == cypher_type,
                    relationships.c.retired.is_(False),
                    relationships.c.disable_cypher.is_(False),
                    relationships.c.relation_kind.is_not(None),
                    relationships.c.id != (relationship_id or ""),
                )
            )
        ).fetchall()
    }
    if len(kinds) != 1:
        return None
    return RelationKind(kinds.pop())


async def suggested_kind(
    conn: "Connection",
    *,
    source_table_id: int,
    source_column: str | None,
    target_table_id: int | None,
    target_column: str | None,
    cardinality: Cardinality | str,
    junction: bool,
    cypher_type: str | None = None,
    relationship_id: str | None = None,
) -> RelationKind:
    """The kind suggested for a relationship from ``source_column`` of ``source_table_id`` (the
    referencing side) to ``target_column`` of ``target_table_id`` (None for a function target).
    ``cypher_type`` is the Cypher name it is served under (None: it is served under none, as a
    relationship with Cypher disabled): a name already in use gives its kind, unless that kind is
    refused for this cardinality (hierarchical on a one-to-one). ``relationship_id`` is its own
    id, never counted as another relationship under its name."""
    named = await name_kind(conn, cypher_type, relationship_id)
    if named is not None and not hierarchy_refused(named, cardinality):
        return named
    card = Cardinality(cardinality)
    many_table, many_column = (
        (target_table_id, target_column)
        if card is Cardinality.one_to_many
        else (source_table_id, source_column)
    )
    return kind_of_shape(
        self_reference=source_table_id == target_table_id,
        junction=junction,
        cardinality=card,
        referencing_unique=await identifies_row(conn, source_table_id, source_column),
        contained=target_table_id is not None
        and await _in_composite_key(conn, many_table, many_column),
        lookup_target=await _lookup_target(
            conn,
            source_table_id=source_table_id,
            target_table_id=target_table_id,
            target_column=target_column,
        ),
    )


async def relationships_of_kind(conn: "Connection", *kinds: RelationKind) -> list[dict]:
    """Every relationship in service of one of ``kinds``, confirmed or suggested, by id: entity
    resolution reads the identity ones to resolve and offers the hierarchical and related ones
    (:data:`provisa.core.models.EDGE_KINDS`) as edges."""
    rows = await conn.execute_core(
        select(relationships)
        .where(
            relationships.c.relation_kind.in_([k.value for k in kinds]),
            relationships.c.retired.is_(False),
        )
        .order_by(relationships.c.id)
    )
    return [dict(r._mapping) for r in rows.fetchall()]


async def suggest_unstated(conn: "Connection") -> None:
    """Give every relationship without a kind the suggested one, unconfirmed: the rule a new
    relationship gets (:func:`suggested_kind`). REQ-2371 (maintainer 2026-12-01): a control plane
    laid out before the kind existed has ``relation_kind`` added to its relationships table as a
    nullable column (``db.add_missing_columns``), and its layout gives each of those rows its
    suggestion at startup, so no reader sees a relationship without a kind. A stored kind,
    suggested or confirmed, is never recomputed. REQ-2371 (amended 2026-12-03): the layout
    (schema.sql) turns a confirmed association into related -- a steward said the two rows are
    different things -- and empties a suggested one, which is suggested here again by the four
    kinds' rule."""
    unstated = (
        await conn.execute_core(
            select(
                relationships.c.id,
                relationships.c.source_table_id,
                relationships.c.source_column,
                relationships.c.target_table_id,
                relationships.c.target_column,
                relationships.c.cardinality,
                relationships.c.via_table_id,
                relationships.c.cypher_type,
                relationships.c.disable_cypher,
            )
            .where(relationships.c.relation_kind.is_(None))
            .order_by(relationships.c.id)
        )
    ).fetchall()
    for row in unstated:
        kind = await suggested_kind(
            conn,
            source_table_id=row.source_table_id,
            source_column=row.source_column,
            target_table_id=row.target_table_id,
            target_column=row.target_column,
            cardinality=row.cardinality,
            junction=row.via_table_id is not None,
            cypher_type=None if row.disable_cypher else row.cypher_type,
            relationship_id=row.id,
        )
        await conn.execute_core(
            update(relationships)
            .where(relationships.c.id == row.id)
            .values(relation_kind=kind.value, relation_kind_confirmed=False)
        )
