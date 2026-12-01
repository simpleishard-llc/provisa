# Copyright (c) 2026 Kenneth Stott
# Canary: 915c4cd5-2379-4017-b2ed-5ca10079b645
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2282 SCOPE: nothing is searched unless tagged.

``entity-search`` on a table searches its varchar columns, on a column only that column, and on a
domain's library sections table its ``body`` column (the sections table is an ordinary table of
the domain, and its other text columns are ids and fingerprints, not prose). With no parameter it
searches for every entity, glossary term and registered table and column name;
``entity-search:<name>[,<name>...]`` narrows it to the entities and terms named. A column's own
tag decides for that column over its table's.
"""

# Requirements: REQ-2282

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from typing import TYPE_CHECKING

from provisa.core.models import split_tag_id

if TYPE_CHECKING:
    from provisa.core.database import Connection

#: The system tag that puts a table's or a column's text in the scanner's scope.
ENTITY_SEARCH_TAG = "entity-search"
#: Between the names of a narrowed ``entity-search:<name>,<name>`` tag.
NAME_SEPARATOR = ","
#: The column of a library sections table that holds its text, and its content fingerprint.
SECTION_BODY = "body"
SECTION_CONTENT_KEY = "content_sha256"
SECTION_ID = "id"


class ScopeRefused(ValueError):
    """An ``entity-search`` assignment refused, with the API code that names why."""

    def __init__(self, message: str, code: str, **params: str | None) -> None:
        super().__init__(message)
        self.code = code
        self.params = params


def narrowing(tag_id: str) -> frozenset[str] | None:
    """The names an assigned ``entity-search`` tag narrows to; None for the bare tag (every
    entity). An empty name (``entity-search:``, ``entity-search:a,,b``) is refused by name."""
    base, param = split_tag_id(tag_id)
    if base != ENTITY_SEARCH_TAG:
        raise ScopeRefused(
            f"{tag_id!r} is not an {ENTITY_SEARCH_TAG} tag", "entity_search.not_search_tag"
        )
    if param is None:
        return None
    names = [n.strip() for n in param.split(NAME_SEPARATOR)]
    if any(not n for n in names):
        raise ScopeRefused(
            f"{tag_id!r} names an empty entity: write {ENTITY_SEARCH_TAG}:<name>[,<name>...]",
            "entity_search.empty_name",
            tag=tag_id,
        )
    return frozenset(names)


def unknown_names(names: frozenset[str] | None, known: Iterable[str]) -> list[str]:
    """The names of a narrowing that are no entity or glossary term of ``known``."""
    if names is None:
        return []
    held = set(known)
    return sorted(n for n in names if n not in held)


@dataclass(frozen=True)
class ScanTarget:
    """One text column the scanner reads: its registered table (id, source, schema, name and
    domain), the column, the names its tag narrows to (None: every entity), and whether the table
    is a domain's library sections table, whose rows are keyed by their content fingerprint."""

    table_id: int
    source_id: str
    schema_name: str
    table_name: str
    domain_id: str
    column_name: str
    names: frozenset[str] | None = None
    sections: bool = False

    @property
    def item_id(self) -> str:
        """The scanner's key of this target."""
        return f"{self.table_id}.{self.column_name}"

    @property
    def source_ref(self) -> str:
        """The ``source_ref`` the link table records for a mention in this column."""
        return f"{self.table_name}.{self.column_name}"

    @property
    def narrowing_key(self) -> str:
        return "*" if self.names is None else NAME_SEPARATOR.join(sorted(self.names))


def targets(
    assignments: Iterable[dict], tables: dict[int, dict], columns: dict[int, list[dict]]
) -> list[ScanTarget]:
    """The scan targets of the ``entity-search`` ``assignments`` (``tag_assignments`` rows: their
    ``tag_id``, ``object_type``, ``table_id`` and ``column_name``). ``tables`` are the registered
    tables by id (``source_id``, ``schema_name``, ``table_name``, ``domain_id`` and whether it is a
    sections table, ``sections``); ``columns`` their columns by table id (``column_name``,
    ``data_type``). Targets come in table id and column order."""
    from provisa.security.masking import is_text_type

    by_table: dict[int, frozenset[str] | None] = {}
    by_column: dict[tuple[int, str], frozenset[str] | None] = {}
    for a in assignments:
        names = narrowing(a["tag_id"])
        if a["object_type"] == "table":
            by_table[a["table_id"]] = names
        elif a["object_type"] == "column":
            by_column[(a["table_id"], a["column_name"])] = names
    chosen: dict[tuple[int, str], frozenset[str] | None] = {}
    for table_id, names in by_table.items():
        table = tables.get(table_id)
        if table is None:
            continue
        if table["sections"]:
            chosen[(table_id, SECTION_BODY)] = names
            continue
        for c in columns.get(table_id, []):
            if c["data_type"] is not None and is_text_type(c["data_type"]):
                chosen[(table_id, c["column_name"])] = names
    chosen.update(by_column)  # a column's own tag decides for it
    out: list[ScanTarget] = []
    for (table_id, column_name), names in sorted(chosen.items()):
        table = tables.get(table_id)
        if table is None:
            continue
        out.append(
            ScanTarget(
                table_id=table_id,
                source_id=table["source_id"],
                schema_name=table["schema_name"],
                table_name=table["table_name"],
                domain_id=table["domain_id"],
                column_name=column_name,
                names=names,
                sections=bool(table["sections"]),
            )
        )
    return out


async def load_targets(conn: "Connection") -> list[ScanTarget]:
    """Every scan target the model's ``entity-search`` tags name."""
    from sqlalchemy import select

    from provisa.core.schema_org import registered_tables, table_columns, tag_assignments
    from provisa.reference_library.domain_tables import SECTIONS, owned_kind

    assigned = [
        dict(r._mapping)
        for r in (
            await conn.execute_core(
                select(
                    tag_assignments.c.tag_id,
                    tag_assignments.c.object_type,
                    tag_assignments.c.table_id,
                    tag_assignments.c.column_name,
                ).where(
                    (tag_assignments.c.base_tag_id == ENTITY_SEARCH_TAG)
                    & tag_assignments.c.object_type.in_(("table", "column"))
                )
            )
        ).fetchall()
    ]
    ids = sorted({a["table_id"] for a in assigned})
    if not ids:
        return []
    tables: dict[int, dict] = {}
    for r in (
        await conn.execute_core(
            select(
                registered_tables.c.id,
                registered_tables.c.source_id,
                registered_tables.c.schema_name,
                registered_tables.c.table_name,
                registered_tables.c.domain_id,
                registered_tables.c.view_sql,
            ).where(registered_tables.c.id.in_(ids))
        )
    ).fetchall():
        row = dict(r._mapping)
        row["sections"] = owned_kind(row) == SECTIONS
        tables[row["id"]] = row
    columns: dict[int, list[dict]] = {}
    for r in (
        await conn.execute_core(
            select(table_columns.c.table_id, table_columns.c.column_name, table_columns.c.data_type)
            .where(table_columns.c.table_id.in_(ids))
            .order_by(table_columns.c.table_id, table_columns.c.column_name)
        )
    ).fetchall():
        columns.setdefault(r.table_id, []).append(dict(r._mapping))
    return targets(assigned, tables, columns)


def link_input_rows(scan_targets: Iterable[ScanTarget]) -> list[dict]:
    """The targets as ``store.declared_columns``-shaped rows, so each domain with a target has a
    link table and each target is one of its inputs (``entities.governance.link_inputs``): a text
    link is governed by the text it was found in. ``entity`` names no entity."""
    from provisa.entities.text.mentions import TEXT_PREFIX

    return [
        {
            "entity": f"{TEXT_PREFIX}scan",
            "table_id": t.table_id,
            "table_name": t.table_name,
            "source_id": t.source_id,
            "schema_name": t.schema_name,
            "domain_id": t.domain_id,
            "column_name": t.column_name,
            "watermark_column": None,
        }
        for t in scan_targets
    ]
