# Copyright (c) 2026 Kenneth Stott
# Canary: dd996fe7-23f2-46c5-b98d-0d671dd490a2
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A numeric column that is part of a key declares its precision and scale (REQ-826, KEY COLUMNS
MUST DECLARE A SIZE): a copy holds a numeric with no size as a double, where two keys above 2^53
can become one value.

The one check, asked by the two writes that declare a key: a table's registration
(``repositories.table``: its primary key, its unique keys, and the keys of the relationships that
stand on it) and a relationship (``repositories.relationship``: its columns at each end and on its
junction). Every route to them -- the forms, the admin API, MCP, a configuration -- is refused
here, with one code."""

# Requirements: REQ-826

from __future__ import annotations

from collections.abc import Collection, Iterable
from typing import TYPE_CHECKING, Any

from sqlalchemy import or_, select

from provisa.compiler.sql_types import key_list
from provisa.core.ir_types import unsized_numeric_column
from provisa.core.schema_org import registered_tables, relationships, table_columns

if TYPE_CHECKING:
    from collections.abc import Mapping

    from provisa.core.database import Connection
    from provisa.core.models import Table


class KeyColumnUnsized(ValueError):
    """Columns of one table that are part of a key and are numeric with no precision and scale."""

    code = "schema.key_column_unsized"

    def __init__(self, table_name: str, columns: Collection[str], *, source_id: str) -> None:
        self.table_name = table_name
        self.source_id = source_id
        self.columns = tuple(columns)
        named = ", ".join(repr(c) for c in self.columns)
        super().__init__(
            f"Table {table_name!r} has a key on a numeric column with no precision and scale: "
            f"{named}. Give the column a size."
        )

    @property
    def params(self) -> dict[str, Any]:
        return {"table": self.table_name, "columns": ", ".join(self.columns)}


def stored_ends(row: "Mapping[str, Any]") -> list[tuple[int | None, tuple[str, ...]]]:
    """A stored relationship's keys: each table it joins, by id, with the columns it is keyed on
    there. A column it does not have (a function's, the junction of one that has none) is NULL."""

    def named(*stored: str | None) -> tuple[str, ...]:
        return tuple(c for s in stored if s is not None for c in key_list(s))

    return [
        (row["source_table_id"], named(row["source_column"])),
        (row["target_table_id"], named(row["target_column"])),
        (row["via_table_id"], named(row["via_source_column"], row["via_target_column"])),
    ]


async def _relationship_columns(conn: "Connection", table_id: int) -> set[str]:
    """The columns of table ``table_id`` that a relationship in service is keyed on."""
    r = relationships.c
    rows = await conn.execute_core(
        select(
            r.source_table_id,
            r.source_column,
            r.target_table_id,
            r.target_column,
            r.via_table_id,
            r.via_source_column,
            r.via_target_column,
        ).where(
            r.retired.is_(False),
            or_(
                r.source_table_id == table_id,
                r.target_table_id == table_id,
                r.via_table_id == table_id,
            ),
        )
    )
    return {
        column
        for row in rows.mappings()
        for end_id, columns in stored_ends(row)
        if end_id == table_id
        for column in columns
    }


async def require_table_keys_sized(
    conn: "Connection",
    table: "Table",
    unsized: Collection[str],
    declared: Collection[str],
    table_id: int,
) -> None:
    """Refuse (:class:`KeyColumnUnsized`) a registration whose ``unsized`` columns (in its order)
    include one of its ``declared`` key columns, or one a relationship is keyed on."""
    if not unsized:
        return
    keys = {*declared, *await _relationship_columns(conn, table_id)}
    refused = [c for c in unsized if c in keys]
    if refused:
        raise KeyColumnUnsized(table.alias or table.table_name, refused, source_id=table.source_id)


async def require_relationship_keys_sized(
    conn: "Connection", ends: Iterable[tuple[int | None, tuple[str, ...]]]
) -> None:
    """Refuse (:class:`KeyColumnUnsized`) a relationship keyed on an unsized numeric: ``ends`` are
    the tables it joins, by id, each with the columns it is keyed on there. An end with no table
    (a function's) has no column."""
    for table_id, columns in ends:
        if table_id is None or not columns:
            continue
        rows = (
            await conn.execute_core(
                select(
                    registered_tables.c.source_id,
                    registered_tables.c.alias,
                    registered_tables.c.table_name,
                    table_columns.c.column_name,
                    table_columns.c.data_type,
                    table_columns.c.subtype,
                    table_columns.c.array_depth,
                )
                .select_from(
                    table_columns.join(
                        registered_tables, table_columns.c.table_id == registered_tables.c.id
                    )
                )
                .where(
                    table_columns.c.table_id == table_id, table_columns.c.column_name.in_(columns)
                )
                .order_by(table_columns.c.id)
            )
        ).fetchall()
        refused = [
            r.column_name
            for r in rows
            if unsized_numeric_column(r.data_type, r.subtype, r.array_depth)
        ]
        if refused:
            raise KeyColumnUnsized(
                rows[0].alias or rows[0].table_name, refused, source_id=rows[0].source_id
            )
