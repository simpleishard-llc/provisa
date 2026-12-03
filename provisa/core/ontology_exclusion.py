# Copyright (c) 2026 Kenneth Stott
# Canary: 7d3e5b90-4c1a-4f8e-9a62-b0d17c3e8a45
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.

"""REQ-1387 (THE TECHNICAL TAG EXCLUDES): the one rule for which columns the ontology leaves out.

A column tagged ``technical`` (REQ-1375) is excluded from the ontology: it holds no glossary term
ref, so it reaches no term, seeds none, sits in no review queue, is not an entity attribute, and
is not counted as uncovered. The tag is the exclusion; there is no second state. Every consumer
reads exclusion here, through the glossary term refs it governs.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy import select

from provisa.core.models import base_tag_id
from provisa.core.schema_org import tag_assignments

if TYPE_CHECKING:
    from provisa.core.database import Connection

#: The system tag whose assignment to a column is that column's exclusion.
EXCLUDING_TAG = "technical"


def excludes(tag_id: str, object_type: str) -> bool:
    """Whether assigning ``tag_id`` to an object of ``object_type`` changes ontology exclusion."""
    return object_type == "column" and base_tag_id(tag_id) == EXCLUDING_TAG


async def excluded_columns(conn: "Connection", table_id: int) -> frozenset[str]:
    """The physical names of the table's columns tagged ``technical``."""
    rows = (
        await conn.execute_core(
            select(tag_assignments.c.column_name).where(
                (tag_assignments.c.table_id == table_id)
                & (tag_assignments.c.object_type == "column")
                & (tag_assignments.c.base_tag_id == EXCLUDING_TAG)
            )
        )
    ).fetchall()
    return frozenset(r.column_name for r in rows)
