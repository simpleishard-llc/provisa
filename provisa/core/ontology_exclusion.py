# Copyright (c) 2026 Kenneth Stott
# Canary: 7d3e5b90-4c1a-4f8e-9a62-b0d17c3e8a45
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.

"""REQ-1387 (THE TECHNICAL TAG EXCLUDES), REQ-1375 (amended 2026-12-08): the one rule for what the
ontology leaves out.

A column tagged ``technical``, or ``not_modeled`` (REQ-1387, COVERAGE STATES), is excluded from the ontology: it holds no glossary term ref, so it
reaches no term, seeds none, sits in no review queue, is not an entity attribute, and is not
counted as uncovered. A table tagged ``technical``, or a table of a technical domain, is excluded
whole: no term derives from it or its columns and none is grounded in it. A domain is technical
when it carries the tag: meta, ontology and ops carry it built in and immutable
(:data:`BUILT_IN_TECHNICAL_DOMAINS`), any other domain when a person tagged it. Every table of a
technical domain is technical by membership, with no tag row of its own, unless a person took
technical off that table (``registered_tables.technical_removed``), which sticks. The tag is the
exclusion; its data stays queryable everywhere. Every consumer reads exclusion here.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy import select

from provisa.core.domain_policy import INTERNAL_DOMAIN_IDS
from provisa.core.models import base_tag_id
from provisa.core.schema_org import tag_assignments

if TYPE_CHECKING:
    from provisa.core.database import Connection

#: The system tag whose assignment to a column, a table or a domain is its exclusion.
EXCLUDING_TAG = "technical"

#: REQ-1375 (amended 2026-12-08, TECHNICAL DOMAINS): the system domains that carry technical built
#: in and immutable -- Provisa's own catalog, ontology and operations domains. No tag row states
#: it, and no person may assign or remove it.
BUILT_IN_TECHNICAL_DOMAINS: frozenset[str] = frozenset(INTERNAL_DOMAIN_IDS)

#: REQ-1387 (amended 2026-12-07, COVERAGE STATES): the system tag recording a person's decision
#: that a column has meaning its description carries. Applied, recorded and removed as technical is
#: on a column, and like it, it leaves the column out of the ontology: the column holds no ref.
#: Unlike technical it is not plumbing, so the Data Product export keeps the column.
NOT_MODELED_TAG = "not_modeled"

#: The system tags whose assignment to a column leaves it out of the ontology.
_COLUMN_EXCLUDING_TAGS = (EXCLUDING_TAG, NOT_MODELED_TAG)

#: The object types whose technical tag changes ontology exclusion.
_EXCLUDING_OBJECT_TYPES = ("column", "table", "domain")


def excludes(tag_id: str, object_type: str) -> bool:
    """Whether assigning ``tag_id`` to an object of ``object_type`` changes ontology exclusion."""
    base = base_tag_id(tag_id)
    if base == NOT_MODELED_TAG:
        return object_type == "column"
    return object_type in _EXCLUDING_OBJECT_TYPES and base == EXCLUDING_TAG


def built_in_technical(object_type: str, domain_id: str | None) -> bool:
    """Whether ``technical`` on this object is built in (a built-in technical domain's), so no
    person assigns or removes it."""
    return object_type == "domain" and domain_id in BUILT_IN_TECHNICAL_DOMAINS


async def excluded_columns(conn: "Connection", table_id: int) -> frozenset[str]:
    """The physical names of the table's columns tagged ``technical`` or ``not_modeled``."""
    rows = (
        await conn.execute_core(
            select(tag_assignments.c.column_name).where(
                (tag_assignments.c.table_id == table_id)
                & (tag_assignments.c.object_type == "column")
                & tag_assignments.c.base_tag_id.in_(_COLUMN_EXCLUDING_TAGS)
            )
        )
    ).fetchall()
    return frozenset(r.column_name for r in rows)


async def technical_domains(conn: "Connection") -> frozenset[str]:
    """Every technical domain: the built-in ones and those a person tagged technical."""
    rows = (
        await conn.execute_core(
            select(tag_assignments.c.domain_id).where(
                (tag_assignments.c.object_type == "domain")
                & (tag_assignments.c.base_tag_id == EXCLUDING_TAG)
            )
        )
    ).fetchall()
    return BUILT_IN_TECHNICAL_DOMAINS | {r.domain_id for r in rows}


async def table_tagged(conn: "Connection", table_id: int) -> bool:
    """Whether the table carries technical of its own (a tag row on the table)."""
    row = (
        await conn.execute_core(
            select(tag_assignments.c.id).where(
                (tag_assignments.c.table_id == table_id)
                & (tag_assignments.c.object_type == "table")
                & (tag_assignments.c.base_tag_id == EXCLUDING_TAG)
            )
        )
    ).fetchone()
    return row is not None
