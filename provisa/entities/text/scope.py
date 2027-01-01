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

The ``natural_language`` system tag on a column marks it as prose and as scanned (amended
2026-12-01: there is no separate search tag and no table-level scan tag). Bare, the column is
searched for every entity, glossary term and registered table and column name;
``natural_language:<name>[,<name>...]`` narrows it to the entities and terms named. Each domain's
library sections table carries the tag on its ``body`` column, applied by the system
(``reference_library.domain_tables.sync``), so documents are scanned by the same rule.
"""

# Requirements: REQ-2282

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from typing import TYPE_CHECKING

from provisa.core.models import split_tag_id
from provisa.entities.reading import once

if TYPE_CHECKING:
    from provisa.core.database import Connection

#: The system tag that puts a column's text in the scanner's scope.
SCAN_TAG = "natural_language"
#: Between the names of a narrowed ``natural_language:<name>,<name>`` tag.
NAME_SEPARATOR = ","
#: A library sections table's content fingerprint and row id columns.
SECTION_CONTENT_KEY = "content_sha256"
SECTION_ID = "id"


class ScopeRefused(ValueError):
    """A ``natural_language`` assignment refused, with the API code that names why."""

    def __init__(self, message: str, code: str, **params: str | None) -> None:
        super().__init__(message)
        self.code = code
        self.params = params


def narrowing(tag_id: str) -> frozenset[str] | None:
    """The names an assigned ``natural_language`` tag narrows its scan to; None for the bare tag
    (every entity). An empty name (``natural_language:``, ``natural_language:a,,b``) is refused
    by name."""
    base, param = split_tag_id(tag_id)
    if base != SCAN_TAG:
        raise ScopeRefused(f"{tag_id!r} is not a {SCAN_TAG} tag", "text_scan.not_scan_tag")
    if param is None:
        return None
    names = [n.strip() for n in param.split(NAME_SEPARATOR)]
    if any(not n for n in names):
        raise ScopeRefused(
            f"{tag_id!r} names an empty entity: write {SCAN_TAG}:<name>[,<name>...]",
            "text_scan.empty_name",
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


def targets(assignments: Iterable[dict], tables: dict[int, dict]) -> list[ScanTarget]:
    """The scan targets of the ``natural_language`` column ``assignments`` (``tag_id``,
    ``table_id`` and ``column_name``: the column's own and its term's, REQ-2145). ``tables`` are the
    registered tables by id (``source_id``, ``schema_name``, ``table_name``, ``domain_id`` and
    whether it is a sections table, ``sections``). A column tagged both on itself and through its
    term is scanned for what either names: the bare tag (every entity), else both narrowings.
    Targets come in table id and column order."""
    chosen: dict[tuple[int, str], frozenset[str] | None] = {}
    for a in assignments:
        key = (a["table_id"], a["column_name"])
        names = narrowing(a["tag_id"])
        if key not in chosen:
            chosen[key] = names
        else:
            held = chosen[key]
            chosen[key] = None if held is None or names is None else held | names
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


@once
async def load_targets(conn: "Connection") -> list[ScanTarget]:
    """Every scan target: each column of a table in service the model's ``natural_language`` tags
    name -- on the column itself, or on its glossary term when the column is text (REQ-2145,
    amended 2026-12-21)."""
    from sqlalchemy import select

    from provisa.core.schema_org import registered_tables
    from provisa.core.term_tags import effective_column_tags
    from provisa.reference_library.domain_tables import SECTIONS, owned_kind

    assigned = [
        {"tag_id": t["tag_id"], "table_id": table_id, "column_name": column_name}
        for (table_id, column_name), tags in (await effective_column_tags(conn)).items()
        for t in tags
        if t["base_tag_id"] == SCAN_TAG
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
            ).where(
                # REQ-2248: a retired table is served no more, and nothing scans it.
                registered_tables.c.id.in_(ids),
                registered_tables.c.retired.is_(False),
            )
        )
    ).fetchall():
        row = dict(r._mapping)
        row["sections"] = owned_kind(row) == SECTIONS
        tables[row["id"]] = row
    return targets(assigned, tables)


def link_input_rows(scan_targets: Iterable[ScanTarget]) -> list[dict]:
    """The targets as ``groundings.entity_sources``-shaped rows, so each domain with a target has a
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
            "formula": None,  # a scanned text column is a stored one
            # A text column joins by no identity relationship: no candidate link is drawn from one.
            "suggested": (),
        }
        for t in scan_targets
    ]


async def column_type(conn: "Connection", table_id: int, column_name: str) -> str | None:
    """The recorded type of a registered column (None when none is recorded): a
    ``natural_language`` column must hold text."""
    from sqlalchemy import select

    from provisa.core.schema_org import table_columns

    row = (
        await conn.execute_core(
            select(table_columns.c.data_type).where(
                (table_columns.c.table_id == table_id)
                & (table_columns.c.column_name == column_name)
            )
        )
    ).fetchone()
    return None if row is None else row.data_type
