# Copyright (c) 2026 Kenneth Stott
# Canary: c25f4146-ff0d-41f0-bbd8-f7bf6257051c
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A registered table's computed columns as the control plane reads them (REQ-2378).

They are stored on the table's own row, not in ``table_columns``, so what asks a column's name, type
or value by joining ``table_columns`` asks here for a computed one."""

# Requirements: REQ-2378

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

import sqlglot.expressions as exp
from sqlalchemy import select

from provisa.compiler.computed_expand import expanded, type_of
from provisa.core.schema_org import registered_tables, table_columns

if TYPE_CHECKING:
    from collections.abc import Iterable

    from provisa.core.database import Connection


@dataclass(frozen=True)
class ComputedRead:
    """A computed column as a read of its table makes it: its expression over the table's stored
    columns alone, and the type of its value (None where it is not known from its inputs')."""

    expression: exp.Expr
    data_type: str | None


async def computed_names(conn: "Connection", table_id: int) -> list[str]:
    """The computed columns of table ``table_id``, in their order."""
    held = (
        await conn.execute_core(
            select(registered_tables.c.computed_columns).where(registered_tables.c.id == table_id)
        )
    ).scalar_one()
    return [c["name"] for c in held]


async def computed_reads(
    conn: "Connection", table_ids: "Iterable[int]"
) -> dict[tuple[int, str], ComputedRead]:
    """Every computed column of ``table_ids``, by (table id, name)."""
    ids = sorted(set(table_ids))
    if not ids:
        return {}
    tables = [
        r
        for r in (
            await conn.execute_core(
                select(
                    registered_tables.c.id,
                    registered_tables.c.table_name,
                    registered_tables.c.computed_columns,
                ).where(registered_tables.c.id.in_(ids))
            )
        ).fetchall()
        if r.computed_columns
    ]
    if not tables:
        return {}
    types: dict[int, dict[str, str | None]] = {t.id: {} for t in tables}
    for c in (
        await conn.execute_core(
            select(
                table_columns.c.table_id, table_columns.c.column_name, table_columns.c.data_type
            ).where(table_columns.c.table_id.in_(list(types)))
        )
    ).fetchall():
        types[c.table_id][c.column_name] = c.data_type
    return {
        (t.id, name): ComputedRead(expression, type_of(expression, types[t.id]))
        for t in tables
        for name, expression in expanded(t.table_name, t.computed_columns, list(types[t.id]))
    }
