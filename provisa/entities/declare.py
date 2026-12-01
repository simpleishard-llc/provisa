# Copyright (c) 2026 Kenneth Stott
# Canary: 3efc76b2-1611-46d6-b9b3-ff32192ca17f
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2281 DECLARATION: tagging a column ``entity:<name>`` declares its table a source of that
entity and is itself the approval of the relationship from that table to the hub.

- An entity column is a varchar: the tag is refused by name on any other type.
- Applying the tag requires the right to create relationships in the column's own domain (no
  cross-domain entity tagging). A person without that right applies it through an ordinary request
  to that domain's stewards, whose approval applies the tag and the relationship together.
- Removing the tag retires the relationship: the next build generates none for the column.
"""

# Requirements: REQ-2281

from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy import select

from provisa.core.models import base_tag_id
from provisa.core.schema_org import table_columns
from provisa.entities.model import ENTITY_TAG, EntityRefused
from provisa.security.masking import is_text_type
from provisa.security.rights import Capability

if TYPE_CHECKING:
    from provisa.core.database import Connection

#: The right that applies an entity tag, in the column's own domain.
DECLARE_RIGHT = Capability.CREATE_RELATIONSHIP.value
#: The request type of an entity tag raised by someone without :data:`DECLARE_RIGHT`.
REQUEST_TYPE = "entity_tag"


def is_entity_tag(tag_id: str) -> bool:
    return base_tag_id(tag_id) == ENTITY_TAG


def varchar_refusal(tag_id: str, column_name: str, data_type: str | None) -> EntityRefused | None:
    """Why ``tag_id`` may not go on column ``column_name`` of ``data_type``, or None."""
    if data_type is not None and is_text_type(data_type):
        return None
    return EntityRefused(
        f"Tag {tag_id!r} declares an entity column, which holds varchar values; column "
        f"{column_name!r} is {data_type or 'of no recorded type'}",
        "entity.tag_not_varchar",
        tag=tag_id,
        column=column_name,
        dataType=data_type,
    )


async def column_type(conn: "Connection", table_id: int, column_name: str) -> str | None:
    """The recorded type of a registered column (None when none is recorded)."""
    row = (
        await conn.execute_core(
            select(table_columns.c.data_type).where(
                (table_columns.c.table_id == table_id)
                & (table_columns.c.column_name == column_name)
            )
        )
    ).fetchone()
    return None if row is None else row.data_type


async def refuse_non_varchar(
    conn: "Connection", tag_id: str, table_id: int, column_name: str
) -> None:
    refused = varchar_refusal(tag_id, column_name, await column_type(conn, table_id, column_name))
    if refused is not None:
        raise refused
