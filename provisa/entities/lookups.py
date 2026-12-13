# Copyright (c) 2026 Kenneth Stott
# Canary: 3e9b7c15-4a82-4d06-b1f9-6c20d8e57a94
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2281 (amended 2026-12-03, LOOKUP IS A KIND): a relationship of kind lookup (REQ-2371) feeds
the referencing entity's attributes with the referenced row's columns, named by table and column,
and yields no edge.

The referencing table is a definition table of a Class of the entity's kind-of closure, as every
table an entity's attributes come from is; the lookup table is the one side by cardinality. Its
columns are attributes of the rows referencing it, so a lookup attribute is located by the
referencing table's key and observed through the referencing column. The referenced key itself is
no attribute (it is the referencing column's value), and neither is any column of a parameterized
table (amended 2026-12-09). A relationship joining a composite key names no one value to check
against the data, so it feeds none."""

# Requirements: REQ-2281, REQ-2371

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from sqlalchemy import select

from provisa.core.models import Cardinality, RelationKind
from provisa.core.schema_org import registered_tables, table_columns

if TYPE_CHECKING:
    from provisa.core.database import Connection


def lookup_ends(rel: Mapping[str, Any]) -> tuple[tuple[int, str], tuple[int, str]] | None:
    """The referencing column and the lookup key a lookup relationship joins, each as (table id,
    column); None for one through a junction, onto a function or of a composite key."""
    if rel["via_table_id"] is not None or rel["target_table_id"] is None:
        return None
    if any(not c or "," in c for c in (rel["source_column"], rel["target_column"])):
        return None
    source = (rel["source_table_id"], rel["source_column"])
    target = (rel["target_table_id"], rel["target_column"])
    if Cardinality(rel["cardinality"]) is Cardinality.one_to_many:
        return target, source
    return source, target


async def lookup_attributes(conn: "Connection", closure: Mapping[int, int]) -> list[dict]:
    """The attributes lookup relationships feed the entity whose Classes' definition tables are
    ``closure`` (table id -> the Class it defines). Each as ``groundings.entity_attributes``
    gives an attribute, of the referencing table and column, with ``lookup``: the lookup table
    (id, registration and domain), its key column, the column that is the attribute and the
    relationship. An attribute is named ``<lookup table>.<column>``; where one table references
    a lookup table through several columns, each is a fact of its own, so its name starts with the
    referencing column."""
    from provisa.core.repositories.relationship_kind import relationships_of_kind
    from provisa.entities.groundings import parameterized_tables

    joined = []
    for rel in await relationships_of_kind(conn, RelationKind.lookup):
        ends = lookup_ends(rel)
        if ends is not None and ends[0][0] in closure:
            joined.append((rel["id"], *ends))
    if not joined:
        return []
    ids = {t for _, many, one in joined for t in (many[0], one[0])}
    tables = {
        r.id: r
        for r in (
            await conn.execute_core(
                select(
                    registered_tables.c.id,
                    registered_tables.c.table_name,
                    registered_tables.c.source_id,
                    registered_tables.c.schema_name,
                    registered_tables.c.domain_id,
                ).where(
                    registered_tables.c.id.in_(ids),
                    registered_tables.c.retired.is_(False),
                    registered_tables.c.withdrawn.is_(False),
                )
            )
        ).fetchall()
    }
    needing = await parameterized_tables(conn, sorted(ids))
    columns: dict[int, list[Any]] = {}
    for c in (
        await conn.execute_core(
            select(table_columns.c.table_id, table_columns.c.column_name, table_columns.c.data_type)
            .where(table_columns.c.table_id.in_(ids))
            .order_by(table_columns.c.table_id, table_columns.c.id)
        )
    ).fetchall():
        columns.setdefault(c.table_id, []).append(c)
    through: dict[tuple[int, int], set[str]] = {}
    for _, many, one in joined:
        through.setdefault((many[0], one[0]), set()).add(many[1])
    out: list[dict] = []
    seen: set[tuple[int, str, int, str]] = set()
    for rel_id, many, one in joined:
        if many[0] not in tables or one[0] not in tables or one[0] in needing:
            continue
        if (*many, *one) in seen:
            continue  # a second relationship over the same columns states the same lookup
        seen.add((*many, *one))
        referencing, looked_up = tables[many[0]], tables[one[0]]
        prefix = "" if len(through[(many[0], one[0])]) == 1 else f"{many[1]}."
        for c in columns.get(one[0], []):
            if c.column_name == one[1]:
                continue
            out.append(
                {
                    "term_id": closure[many[0]],
                    "table_id": many[0],
                    "table_name": referencing.table_name,
                    "domain_id": referencing.domain_id,
                    "column_name": many[1],
                    "data_type": c.data_type,
                    "attribute": f"{prefix}{looked_up.table_name}.{c.column_name}",
                    "lookup": {
                        "relationship": rel_id,
                        "table_id": one[0],
                        "table_name": looked_up.table_name,
                        "source_id": looked_up.source_id,
                        "schema_name": looked_up.schema_name,
                        "domain_id": looked_up.domain_id,
                        "key_column": one[1],
                        "column_name": c.column_name,
                    },
                }
            )
    return out
