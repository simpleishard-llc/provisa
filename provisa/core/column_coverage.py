# Copyright (c) 2026 SimpleIsHard LLC
# Canary: 0deb82cf-bc75-4c01-b096-f0e2b83b566e
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-1387 (amended 2026-12-07, COVERAGE STATES): how much of the model the ontology covers.

A non-technical column is in exactly one coverage state:

- ``covered``: an identifier of a class (its ref is on a table's Class term), or grounding a
  property term that is not draft;
- ``provisional``: grounding a draft term;
- ``not_modeled``: carrying the ``not_modeled`` system tag, a person's decision that the column's
  meaning is carried by its description. Like ``technical`` on a column it leaves the column out
  of the ontology (:mod:`provisa.core.ontology_exclusion`), so the column holds no ref;
- ``uncovered``: none of these, described (the column has a description) or undescribed.

The coverage percentage is covered and provisional over every non-technical column that is not
not-modeled: a not-modeled column counts in neither part.

A technical column is not counted: one tagged technical, one of a technical table or of a table of
a technical domain (REQ-1375, amended 2026-12-08), and a native-filter pseudo-column, which is query
machinery and derives no term (REQ-1387). A retired table or column is out of service and is not
counted either (REQ-2248). Nor is a table of a system domain or a derived or internal table, technical
removed or not (REQ-1387, amended 2026-12-15: :mod:`provisa.core.health_scope`).
"""

# Requirements: REQ-1387, REQ-1375

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

from sqlalchemy import select

from provisa.core.glossary import term_status
from provisa.core.health_scope import health_tables
from provisa.core.ontology_exclusion import (
    EXCLUDING_TAG,
    NOT_MODELED_TAG,
    technical_domains,
)
from provisa.core.schema_org import (
    glossary_term_refs,
    glossary_terms,
    registered_tables,
    table_columns,
    tag_assignments,
)

if TYPE_CHECKING:
    from collections.abc import Iterable

    from provisa.core.database import Connection

State = Literal["covered", "provisional", "not_modeled", "uncovered"]

#: The prefix of a native-filter pseudo-column's name (REQ-1387: query machinery, no term).
_NATIVE_FILTER_PREFIX = "_nf_"


@dataclass(frozen=True)
class RefTerm:
    """The term a column's ref is on: whether it is a table's Class, and its status."""

    is_class: bool
    status: str  # provisa.core.glossary.term_status


def coverage_state(*, not_modeled: bool, ref: RefTerm | None) -> State:
    """The coverage state of a non-technical column carrying the not modeled tag or not, whose ref
    is on ``ref`` (None for a column holding no ref)."""
    if not_modeled:
        return "not_modeled"
    if ref is None:
        return "uncovered"
    if ref.is_class:
        return "covered"
    return "provisional" if ref.status == "draft" else "covered"


@dataclass(frozen=True)
class Coverage:
    """The four counts, the uncovered split into described and undescribed."""

    covered: int
    provisional: int
    not_modeled: int
    uncovered_described: int
    uncovered_undescribed: int

    @property
    def uncovered(self) -> int:
        return self.uncovered_described + self.uncovered_undescribed

    @property
    def percent(self) -> float | None:
        """Covered and provisional over the columns that are not not-modeled; None when there is
        no such column, since a share of nothing is not a number."""
        counted = self.covered + self.provisional + self.uncovered
        if counted == 0:
            return None
        return round(100.0 * (self.covered + self.provisional) / counted, 1)


@dataclass(frozen=True)
class ColumnCoverage:
    """One non-technical column and its coverage state."""

    table_id: int
    table_ref: str
    domain_id: str
    column: str
    state: State
    described: bool


def tally(rows: "Iterable[ColumnCoverage]") -> Coverage:
    """The four counts of ``rows``."""
    counts = {"covered": 0, "provisional": 0, "not_modeled": 0, "described": 0, "undescribed": 0}
    for row in rows:
        if row.state == "uncovered":
            counts["described" if row.described else "undescribed"] += 1
        else:
            counts[row.state] += 1
    return Coverage(
        covered=counts["covered"],
        provisional=counts["provisional"],
        not_modeled=counts["not_modeled"],
        uncovered_described=counts["described"],
        uncovered_undescribed=counts["undescribed"],
    )


async def _column_tags(conn: "Connection") -> dict[tuple[int, str], set[str]]:
    rows = (
        await conn.execute_core(
            select(
                tag_assignments.c.table_id,
                tag_assignments.c.column_name,
                tag_assignments.c.base_tag_id,
            ).where(
                (tag_assignments.c.object_type == "column")
                & tag_assignments.c.base_tag_id.in_((EXCLUDING_TAG, NOT_MODELED_TAG))
            )
        )
    ).fetchall()
    out: dict[tuple[int, str], set[str]] = {}
    for r in rows:
        out.setdefault((r.table_id, r.column_name), set()).add(r.base_tag_id)
    return out


async def technical_columns(conn: "Connection") -> set[tuple[int, str]]:
    """Every column tagged technical, as (table id, column name)."""
    return {at for at, tags in (await _column_tags(conn)).items() if EXCLUDING_TAG in tags}


async def _technical_tables(conn: "Connection") -> set[int]:
    rows = (
        await conn.execute_core(
            select(tag_assignments.c.table_id).where(
                (tag_assignments.c.object_type == "table")
                & (tag_assignments.c.base_tag_id == EXCLUDING_TAG)
            )
        )
    ).fetchall()
    return {r.table_id for r in rows}


async def _ref_terms(conn: "Connection") -> dict[tuple[int, str], RefTerm]:
    classes = {
        r.class_term_id
        for r in (
            await conn.execute_core(
                select(registered_tables.c.class_term_id).where(
                    registered_tables.c.class_term_id.is_not(None)
                )
            )
        ).fetchall()
    }
    rows = (
        await conn.execute_core(
            select(
                glossary_term_refs.c.table_id,
                glossary_term_refs.c.column_name,
                glossary_terms.c.id,
                glossary_terms.c.approved,
                glossary_terms.c.deprecated,
                glossary_terms.c.deprecation_asserted,
                glossary_terms.c.retired,
            )
            .select_from(
                glossary_term_refs.join(
                    glossary_terms, glossary_terms.c.id == glossary_term_refs.c.term_id
                )
            )
            .where(glossary_term_refs.c.table_id.is_not(None))
        )
    ).fetchall()
    return {
        (r.table_id, r.column_name): RefTerm(
            is_class=r.id in classes, status=term_status(dict(r._mapping))
        )
        for r in rows
    }


async def column_coverage(conn: "Connection") -> list[ColumnCoverage]:
    """Every non-technical column of a registered table in service, with its coverage state, by
    table and column."""
    technical_domain_ids = await technical_domains(conn)
    tagged_tables = await _technical_tables(conn)
    tables = {
        r.id: r
        for r in (
            await conn.execute_core(
                select(
                    registered_tables.c.id,
                    registered_tables.c.source_id,
                    registered_tables.c.schema_name,
                    registered_tables.c.table_name,
                    registered_tables.c.domain_id,
                    registered_tables.c.technical_removed,
                ).where(registered_tables.c.retired.is_(False), health_tables())
            )
        ).fetchall()
        # REQ-1375 (amended 2026-12-08): technical of its own, or by its domain unless removed.
        if r.id not in tagged_tables
        and not (r.domain_id in technical_domain_ids and not r.technical_removed)
    }
    tags = await _column_tags(conn)
    refs = await _ref_terms(conn)
    columns = (
        await conn.execute_core(
            select(
                table_columns.c.table_id,
                table_columns.c.column_name,
                table_columns.c.description,
                table_columns.c.native_filter_type,
            ).where(table_columns.c.table_id.in_(list(tables)) & table_columns.c.retired.is_(False))
        )
    ).fetchall()
    out: list[ColumnCoverage] = []
    for c in columns:
        if c.native_filter_type is not None or c.column_name.startswith(_NATIVE_FILTER_PREFIX):
            continue
        held = tags.get((c.table_id, c.column_name), set())
        if EXCLUDING_TAG in held:
            continue
        table = tables[c.table_id]
        out.append(
            ColumnCoverage(
                table_id=c.table_id,
                table_ref=f"{table.source_id}.{table.schema_name}.{table.table_name}",
                domain_id=table.domain_id,
                column=c.column_name,
                state=coverage_state(
                    not_modeled=NOT_MODELED_TAG in held, ref=refs.get((c.table_id, c.column_name))
                ),
                described=c.description is not None and c.description.strip() != "",
            )
        )
    return sorted(out, key=lambda r: (r.table_ref, r.column))
