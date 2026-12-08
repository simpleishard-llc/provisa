# Copyright (c) 2026 SimpleIsHard LLC
# Canary: 8d2e6b14-37c9-4f0a-a5e1-c4b7f29d0e86
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2281 (amended 2026-12-07, ATTRIBUTES FROM THE TERM) and REQ-2141 (amended 2026-12-07,
CLASSES AND PROPERTIES SHOWN): a Class's attributes, its Properties.

A Class's attributes are the columns of its definition tables (the tables it grounds) other than
its keys and identifiers (:func:`provisa.core.class_identifiers.table_identifiers`, a view's
projected keys among them) and its foreign identifiers (the columns that refer to another table's
rows by a declared relationship). Keys and identifiers are never Properties: each is shorthand for
the Class's instances. Each attribute is named by the Property term grounded in its column where
there is one, else by the column's name. An entity whose term is a Class has these attributes; the
Class card's Properties list shows them.
"""

# Requirements: REQ-2281, REQ-2141

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from sqlalchemy import select

from provisa.core.class_identifiers import table_identifiers
from provisa.core.repositories.glossary import foreign_identifiers, term_role
from provisa.core.schema_org import (
    glossary_term_refs,
    glossary_terms,
    registered_tables,
    table_columns,
)

if TYPE_CHECKING:
    from provisa.core.database import Connection


@dataclass(frozen=True)
class ClassAttribute:
    """One attribute column of a Class's definition table: the table (its id, registered name and
    domain), the column and its data type, and the attribute's name -- the Property term grounded
    in the column (``property_term_id``, ``property_term``) where there is one, else the column's
    name."""

    table_id: int
    table_name: str
    domain_id: str
    column_name: str
    data_type: str | None
    property_term_id: int | None
    property_term: str | None

    @property
    def name(self) -> str:
        return self.property_term if self.property_term is not None else self.column_name


async def class_attribute_columns(conn: "Connection", term_id: int) -> list[ClassAttribute]:
    """REQ-2281 (amended 2026-12-07, ATTRIBUTES FROM THE TERM): the attribute columns of Class
    ``term_id``: every column of each table it grounds (retired tables aside) that is neither a key
    nor an identifier of that table nor a foreign identifier, each named by the Property term
    grounded in it where there is one. Empty for a term that grounds no table (a Property or a
    Concept). In table, then column registration order."""
    tables = (
        await conn.execute_core(
            select(
                registered_tables.c.id,
                registered_tables.c.table_name,
                registered_tables.c.domain_id,
            )
            .where(
                (registered_tables.c.class_term_id == term_id)
                & registered_tables.c.retired.is_(False)
            )
            .order_by(registered_tables.c.domain_id, registered_tables.c.table_name)
        )
    ).fetchall()
    out: list[ClassAttribute] = []
    for t in tables:
        excluded = {*await table_identifiers(conn, t.id), *await foreign_identifiers(conn, t.id)}
        columns = (
            await conn.execute_core(
                select(
                    table_columns.c.column_name,
                    table_columns.c.data_type,
                    glossary_term_refs.c.term_id,
                    glossary_terms.c.name.label("term_name"),
                )
                .outerjoin(
                    glossary_term_refs,
                    (glossary_term_refs.c.table_id == table_columns.c.table_id)
                    & (glossary_term_refs.c.column_name == table_columns.c.column_name),
                )
                .outerjoin(glossary_terms, glossary_terms.c.id == glossary_term_refs.c.term_id)
                .where(table_columns.c.table_id == t.id)
                .order_by(table_columns.c.id)
            )
        ).fetchall()
        for c in columns:
            if c.column_name in excluded:
                continue
            # A column ref held by a Class (a name it holds, REQ-1387) names no Property.
            prop = c.term_id is not None and await term_role(conn, c.term_id) == "property"
            out.append(
                ClassAttribute(
                    table_id=t.id,
                    table_name=t.table_name,
                    domain_id=t.domain_id,
                    column_name=c.column_name,
                    data_type=c.data_type,
                    property_term_id=c.term_id if prop else None,
                    property_term=c.term_name if prop else None,
                )
            )
    return out
