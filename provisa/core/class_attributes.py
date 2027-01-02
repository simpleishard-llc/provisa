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
Class card's Properties list shows them. Read the other way they say which Classes a Property is a
Property of (:func:`property_classes`); the foreign identifiers say which Classes a Class is
related to (:func:`related_classes`).
"""

# Requirements: REQ-2281, REQ-2141

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

from sqlalchemy import or_, select

from provisa.core.class_identifiers import table_identifiers
from provisa.core.repositories.glossary import foreign_identifiers, term_role
from provisa.core.schema_org import (
    glossary_term_refs,
    glossary_terms,
    registered_tables,
    relationships,
    table_columns,
)

if TYPE_CHECKING:
    from provisa.core.database import Connection


@dataclass(frozen=True)
class ClassAttribute:
    """One attribute column of a Class's definition table: the table (its id, registered name, alias
    and domain), the column, its alias and its data type, and the attribute's name -- the Property term grounded
    in the column (``property_term_id``, ``property_term``) where there is one, else the column's
    name."""

    table_id: int
    table_name: str
    table_alias: str | None
    domain_id: str
    column_name: str
    column_alias: str | None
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
                registered_tables.c.alias,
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
                    table_columns.c.alias,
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
                    table_alias=t.alias,
                    domain_id=t.domain_id,
                    column_name=c.column_name,
                    column_alias=c.alias,
                    data_type=c.data_type,
                    property_term_id=c.term_id if prop else None,
                    property_term=c.term_name if prop else None,
                )
            )
    return out


@dataclass(frozen=True)
class PropertyClass:
    """A Class (``term_id``, ``name``) a Property is a Property of, by one column of its definition
    tables that the Property names."""

    term_id: int
    name: str
    table_id: int
    column_name: str


async def property_classes(conn: "Connection", term_id: int) -> list[PropertyClass]:
    """REQ-2141 (amended 2026-12-07, CLASSES AND PROPERTIES SHOWN): the Classes Property ``term_id``
    is a Property of: each Class with an attribute column (:func:`class_attribute_columns`) the
    term names, once for every such column. Empty for a term that is no Property, or whose columns
    are in no Class's table."""
    classes = (
        await conn.execute_core(
            select(glossary_terms.c.id, glossary_terms.c.name)
            .join(registered_tables, registered_tables.c.class_term_id == glossary_terms.c.id)
            .join(glossary_term_refs, glossary_term_refs.c.table_id == registered_tables.c.id)
            .where(glossary_term_refs.c.term_id == term_id)
            .distinct()
            .order_by(glossary_terms.c.name, glossary_terms.c.id)
        )
    ).fetchall()
    return [
        PropertyClass(c.id, c.name, a.table_id, a.column_name)
        for c in classes
        for a in await class_attribute_columns(conn, c.id)
        if a.property_term_id == term_id
    ]


@dataclass(frozen=True)
class RelatedClass:
    """A Class (``term_id``, ``name``) related to another by one foreign identifier: column
    ``column_name`` of ``table_id``, which refers to the rows of ``target_table_id``. ``direction``
    says whose table holds it: the Class asked about (``refers_to``) or this one
    (``referred_to_by``)."""

    direction: Literal["refers_to", "referred_to_by"]
    term_id: int
    name: str
    table_id: int
    column_name: str
    target_table_id: int


async def related_classes(conn: "Connection", term_id: int) -> list[RelatedClass]:
    """REQ-2141 (amended 2026-12-07, CLASSES AND PROPERTIES SHOWN): the Classes Class ``term_id`` is
    related to, from foreign identifiers (:func:`foreign_identifiers`) in both directions, once for
    each. A reference within the Class itself relates it to no other. Retired tables aside."""
    rows = (
        await conn.execute_core(
            select(
                registered_tables.c.id, glossary_terms.c.id.label("term_id"), glossary_terms.c.name
            )
            .join(glossary_terms, glossary_terms.c.id == registered_tables.c.class_term_id)
            .where(registered_tables.c.retired.is_(False))
        )
    ).fetchall()
    class_of = {r.id: (r.term_id, r.name) for r in rows}
    own = {table_id for table_id, (held, _) in class_of.items() if held == term_id}
    # Only a table in a relationship with one of the Class's tables can hold a reference to or from it.
    ends = (
        relationships.c.source_table_id,
        relationships.c.target_table_id,
        relationships.c.via_table_id,
    )
    beside = (
        await conn.execute_core(select(*ends).where(or_(*(end.in_(sorted(own)) for end in ends))))
    ).fetchall()
    out: list[RelatedClass] = []
    for table_id in sorted({t for row in beside for t in row if t in class_of}):
        for column, target in (await foreign_identifiers(conn, table_id)).items():
            if target not in class_of or (table_id in own) == (target in own):
                continue
            outward = table_id in own
            other, name = class_of[target if outward else table_id]
            out.append(
                RelatedClass(
                    direction="refers_to" if outward else "referred_to_by",
                    term_id=other,
                    name=name,
                    table_id=table_id,
                    column_name=column,
                    target_table_id=target,
                )
            )
    return sorted(out, key=lambda r: (r.name, r.term_id, r.table_id, r.column_name))
