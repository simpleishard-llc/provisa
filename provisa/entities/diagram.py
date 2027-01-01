# Copyright (c) 2026 Kenneth Stott
# Canary: 99e71496-abc8-42d4-998e-1c7441a5eb7d
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2459: what each table is to the entities in service, as the ERD's Entities view draws it.

A table whose rows are an entity is one of the entity's own confirmed sources
(:func:`provisa.entities.groundings.entity_sources`), and is drawn in its box. A table that only
refers to an entity holds its key, and stays a table linked to the box."""

# Requirements: REQ-2459, REQ-2281

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from sqlalchemy import select

from provisa.core.models import EDGE_KINDS
from provisa.core.repositories.relationship_kind import relationships_of_kind
from provisa.core.schema_org import registered_tables
from provisa.entities import groundings, store

if TYPE_CHECKING:
    from provisa.core.database import Connection


@dataclass(frozen=True)
class EntityTables:
    """The tables of the entity ``name``: those whose rows are it (``tables``), and those that only
    refer to it (``references``), by id."""

    name: str
    definition: str | None
    tables: tuple[int, ...]
    references: tuple[int, ...]


async def entity_tables(conn: "Connection") -> list[EntityTables]:
    """Every entity in service with its tables. A table is in at most one entity's ``tables``: its
    rows are one thing (:func:`_row_entity`)."""
    listed = await store.list_entities(conn)
    closures = {
        e["name"]: set(await groundings.kind_of_closure(conn, e["term_id"])) for e in listed
    }
    fed: dict[int, set[str]] = {}
    keys: dict[int, tuple[str, ...]] = {}
    for s in await groundings.entity_sources(conn):
        # An attribute read through a lookup is held by the lookup's table (a pet's breed name by
        # breeds), whose rows are not the entity.
        if s["lookup"] is None:
            fed.setdefault(s["table_id"], set()).add(s["entity"])
            keys[s["table_id"]] = tuple(s["key_columns"])
    classes = {
        r.id: r.class_term_id
        for r in (
            await conn.execute_core(
                select(registered_tables.c.id, registered_tables.c.class_term_id).where(
                    registered_tables.c.id.in_(sorted(fed))
                )
            )
        ).fetchall()
    }
    terms = {e["name"]: e["term_id"] for e in listed}
    rows_are = {t: _row_entity(names, classes[t], closures, terms) for t, names in fed.items()}
    refers: dict[str, set[int]] = {e["name"]: set() for e in listed}
    for table_id, names in fed.items():
        for name in names:
            own = rows_are[table_id]
            # A table that is a narrower entity's (an employee's) is no reference to the broader
            # one (a person): its rows are both.
            if own != name and (own is None or terms[own] not in closures[name]):
                refers[name].add(table_id)
    for e in listed:
        held = await groundings.entity_groundings_of(conn, e["term_id"])
        refers[e["name"]] |= {t for t, _ in await groundings.foreign_keys(conn, held)}
    for table_id, referenced in await _key_references(conn, keys):
        own = rows_are[referenced]
        if own is not None:
            refers[own].add(table_id)
    return [
        EntityTables(
            name=e["name"],
            definition=e["definition"],
            tables=tuple(sorted(t for t, own in rows_are.items() if own == e["name"])),
            references=tuple(sorted(t for t in refers[e["name"]] if rows_are.get(t) != e["name"])),
        )
        for e in listed
    ]


def _row_entity(
    names: set[str], class_term: int | None, closures: dict[str, set[int]], terms: dict[str, int]
) -> str | None:
    """Which of the entities ``names`` a table feeds its rows are: of those its Class term is a
    kind of (all of them where it is a kind of none), the narrowest. None where several remain:
    the table is no one entity's, and stays a table that refers to each."""
    of_class = {n for n in names if class_term in closures[n]}
    candidates = of_class or names
    narrowest = [
        n
        for n in candidates
        if not any(terms[m] in closures[n] for m in candidates if terms[m] != terms[n])
    ]
    return narrowest[0] if len(narrowest) == 1 else None


async def _key_references(
    conn: "Connection", keys: dict[int, tuple[str, ...]]
) -> list[tuple[int, int]]:
    """``(table, referenced table)`` for each hierarchical or related relationship joining a table
    directly to the key of an entity's table (``keys``): the table holds the entity's key,
    whichever of the two ends the relationship is declared from."""
    out: list[tuple[int, int]] = []
    for rel in await relationships_of_kind(conn, *EDGE_KINDS):
        if rel["target_table_id"] is None or rel["via_table_id"] is not None:
            continue
        source = (rel["source_table_id"], rel["source_column"])
        target = (rel["target_table_id"], rel["target_column"])
        if target[1] in keys.get(target[0], ()):
            out.append((source[0], target[0]))
        elif source[1] in keys.get(source[0], ()):
            out.append((target[0], source[0]))
    return out
