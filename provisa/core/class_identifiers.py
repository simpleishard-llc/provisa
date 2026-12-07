# Copyright (c) 2026 SimpleIsHard LLC
# Canary: 3f8c1e52-7a94-4d06-b2e1-95c0d4a7e613
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2141 (amended 2026-12-07, "name is an identifier"): the one rule for a table's identifiers,
the columns its Class holds beside the references to it.

- A key: the primary key, an alternate key (``is_alternate_key``) or the column of a
  single-column declared unique constraint (REQ-1093).
- An identifier: a column carrying the ``identifier`` tag, a soft identifier (KEYS AND
  IDENTIFIERS, 2026-12-05). The tag is the judgment; removing it makes the column an ordinary
  column again. A soft identifier is not a key: it changes no primary key, uniqueness or row IRI.

Each follows its table's Class. The UI states the same rule as ``tableIdentifiers``
(provisa-ui/src/components/admin/tableIdentifiers.ts).
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Literal

from sqlalchemy import select

from provisa.core.models import base_tag_id
from provisa.core.schema_org import registered_tables, table_columns, tag_assignments

if TYPE_CHECKING:
    from collections.abc import Iterable

    from provisa.core.database import Connection

#: The system tag whose assignment to a column makes it a soft identifier of its table's Class.
IDENTIFIER_TAG = "identifier"

Kind = Literal["key", "identifier"]


def identifier_kinds(
    *,
    primary: "Iterable[str]",
    alternate: "Iterable[str]",
    unique_constraints: "Iterable[dict]",
    tagged: "Iterable[str]",
) -> dict[str, Kind]:
    """Each identifier column with its kind: ``key`` for a primary key, an alternate key or a
    single-column unique constraint's column; ``identifier`` for a column tagged identifier that
    is no key. ``unique_constraints`` as stored, UniqueConstraint.model_dump() ({name, columns})."""
    out: dict[str, Kind] = dict.fromkeys(tagged, "identifier")
    out.update(dict.fromkeys(primary, "key"))
    out.update(dict.fromkeys(alternate, "key"))
    out.update({u["columns"][0]: "key" for u in unique_constraints if len(u["columns"]) == 1})
    return out


async def table_identifiers(conn: "Connection", table_id: int) -> dict[str, Kind]:
    """The identifier columns of ``table_id`` with their kinds (:func:`identifier_kinds`)."""
    columns = (
        await conn.execute_core(
            select(
                table_columns.c.column_name,
                table_columns.c.is_primary_key,
                table_columns.c.is_alternate_key,
            ).where(table_columns.c.table_id == table_id)
        )
    ).fetchall()
    uniques = (
        await conn.execute_core(
            select(registered_tables.c.unique_constraints).where(registered_tables.c.id == table_id)
        )
    ).scalar_one()
    tagged = (
        await conn.execute_core(
            select(tag_assignments.c.column_name).where(
                (tag_assignments.c.table_id == table_id)
                & (tag_assignments.c.object_type == "column")
                & (tag_assignments.c.base_tag_id == IDENTIFIER_TAG)
            )
        )
    ).fetchall()
    return identifier_kinds(
        primary=[c.column_name for c in columns if c.is_primary_key],
        alternate=[c.column_name for c in columns if c.is_alternate_key],
        unique_constraints=uniques,
        tagged=[r.column_name for r in tagged],
    )


def moves_identifiers(tag_id: str, object_type: str) -> bool:
    """Whether assigning ``tag_id`` to an object of ``object_type`` changes a table's
    identifiers, so its refs follow at once."""
    return object_type == "column" and base_tag_id(tag_id) == IDENTIFIER_TAG
