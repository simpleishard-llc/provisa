# Copyright (c) 2026 Kenneth Stott
# Canary: 0a20332b-28a6-4151-9a5c-795193042c02
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2282 (amended 2026-12-12, NL_TIMESTAMP): the ``nl_timestamp`` system tag, on the column that
says when its row's text last changed.

Embedding reads only the rows past the tagged column. The tag is separate from the table's
watermark column, which decides how a copy is refreshed: the tag never changes a copy, a
subscription or a query. It goes on a column only, of a date and time type, at most one per table.
"""

# Requirements: REQ-2282

from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy import delete, select

from provisa.core.ir_types import to_ir
from provisa.core.schema_org import registered_tables, table_columns, tag_assignments

if TYPE_CHECKING:
    from provisa.core.database import Connection
    from provisa.core.models import TagAssignment

NL_TIMESTAMP_TAG = "nl_timestamp"

#: The IR types that hold a date and a time. A ``date`` alone is not one: a second change on the
#: same day is not past the first. Nor is a ``time``, which starts over each day.
DATE_AND_TIME_IR = frozenset({"timestamp", "timestamptz"})


class NlTimestampRefused(ValueError):
    """An ``nl_timestamp`` assignment refused, with the API code and values that name why."""

    def __init__(self, message: str, code: str, **params: str | None) -> None:
        super().__init__(message)
        self.code = code
        self.params = {"tag": NL_TIMESTAMP_TAG, **params}


async def admit(conn: "Connection", assignment: "TagAssignment") -> None:
    """Refuse an ``nl_timestamp`` assignment that may not be made (:class:`NlTimestampRefused`):
    on anything but a column, on a column that holds no date and time, or on a table whose other
    column carries the tag. A retired column is in no table any more, so the tag leaves it for the
    column assigned here. Every writer of an assignment passes here (``repositories.tag``)."""
    if assignment.object_type != "column":
        raise NlTimestampRefused(
            f"{NL_TIMESTAMP_TAG} goes on a column, not on a {assignment.object_type}",
            "tag.nl_timestamp_column_only",
            objectType=assignment.object_type,
        )
    # The table's row is held to the end of the transaction, so two assignments on its columns
    # come one after the other and the second sees the first.
    await conn.execute_core(
        select(registered_tables.c.id)
        .where(registered_tables.c.id == assignment.table_id)
        .with_for_update()
    )
    columns = {
        r.column_name: r
        for r in (
            await conn.execute_core(
                select(
                    table_columns.c.column_name,
                    table_columns.c.data_type,
                    table_columns.c.retired,
                ).where(table_columns.c.table_id == assignment.table_id)
            )
        ).fetchall()
    }
    column = columns.get(str(assignment.column_name))
    if column is None:
        raise NlTimestampRefused(
            f"{NL_TIMESTAMP_TAG} names column {assignment.column_name!r}, which the table does "
            "not register",
            "tag.nl_timestamp_no_column",
            column=assignment.column_name,
        )
    if to_ir(column.data_type) not in DATE_AND_TIME_IR:
        raise NlTimestampRefused(
            f"{NL_TIMESTAMP_TAG} marks when a row's text last changed, a date and time; column "
            f"{assignment.column_name!r} is {column.data_type}",
            "tag.nl_timestamp_not_date_and_time",
            column=assignment.column_name,
            type=column.data_type,
        )
    others = [
        r.column_name
        for r in (
            await conn.execute_core(
                select(tag_assignments.c.column_name).where(
                    tag_assignments.c.base_tag_id == NL_TIMESTAMP_TAG,
                    tag_assignments.c.table_id == assignment.table_id,
                    tag_assignments.c.column_name != assignment.column_name,
                )
            )
        ).fetchall()
    ]
    in_service = [name for name in others if name in columns and not columns[name].retired]
    if in_service:
        raise NlTimestampRefused(
            f"a table has at most one {NL_TIMESTAMP_TAG} column, and column {in_service[0]!r} is "
            "this one's: take the tag off it first",
            "tag.nl_timestamp_taken",
            column=assignment.column_name,
            held_by=in_service[0],
        )
    if others:
        await conn.execute_core(
            delete(tag_assignments).where(
                tag_assignments.c.base_tag_id == NL_TIMESTAMP_TAG,
                tag_assignments.c.table_id == assignment.table_id,
                tag_assignments.c.column_name.in_(others),
            )
        )
