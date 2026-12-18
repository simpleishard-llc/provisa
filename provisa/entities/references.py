# Copyright (c) 2026 Kenneth Stott
# Canary: 87f47945-3fa1-44c9-a28d-a9e630b612d2
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2281 CROSS-DOMAIN REFERENCES and GOVERNANCE: what a reader sees of an entity's references.

A reader sees a domain's links only by reading that domain's link table, and a link drawn from a
column the reader cannot see is not the reader's. References in domains the reader cannot read are
shown as a count with no names or values, unless the entity's disclosure setting hides even the
count. Excluded links never reach this point: the build does not write them.

The links of a domain the reader reads are read from its link table through the governed
pipeline as the reader (:func:`link_read_sql`): the rules and masks derived from the table's inputs
(``entities.governance``) apply to them as to any query of the reader's.
"""

# Requirements: REQ-2281

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass

from sqlglot import exp


#: The links an entity's references are drawn from: a matched or candidate name or identifier
#: (never an attribute, which is carried, nor an unmatched row: REQ-2281, amended 2026-12-01; a
#: candidate too common to merge, REQ-2372). A row locator is never written to a link table
#: (``build.LOCATOR``, amended 2026-12-02).
#: Built as the tree ``role <> 'attribute' AND match IN (...)`` reads as (REQ-913).
_REFERENCE_MATCHES = ("exact", "name", "candidate", "fuzzy")


def reference_links() -> exp.Expr:
    """The condition a link table row is one of an entity's references by (see above)."""
    return exp.And(
        this=exp.NEQ(this=exp.column("role"), expression=exp.Literal.string("attribute")),
        expression=exp.In(
            this=exp.column("match"),
            expressions=[exp.Literal.string(m) for m in _REFERENCE_MATCHES],
        ),
    )


@dataclass(frozen=True)
class Link:
    """One link of an entity, as its domain's link table holds it."""

    domain_id: str
    table_name: str
    column_name: str
    raw_value: str
    hub_key: str
    score: float
    #: REQ-2281 (amended 2026-12-04): the rung that resolved the link's row (``build.RUNGS``,
    #: ``probabilistic`` or ``unresolved``) and the key space it resolved in (NULL for a name).
    rung: str
    rung_key_space: str | None


@dataclass(frozen=True)
class References:
    """What a reader sees: the links it may read, grouped by domain, table and column, and how
    many more there are in domains it cannot read (None when the disclosure hides the count)."""

    grouped: dict[str, dict[str, dict[str, list[Link]]]]
    hidden_count: int | None


def references(
    links: Iterable[Link],
    *,
    reads_domain: Callable[[str], bool],
    sees_column: Callable[[str, str, str], bool],
    disclosure: str,
) -> References:
    """The references of ``links`` a reader sees. ``reads_domain(domain)`` is whether the reader
    reads that domain's link table; ``sees_column(domain, table, column)`` whether the reader sees
    the column a link is drawn from (its column visibility)."""
    grouped: dict[str, dict[str, dict[str, list[Link]]]] = {}
    hidden = 0
    for link in links:
        if not reads_domain(link.domain_id):
            hidden += 1
            continue
        if not sees_column(link.domain_id, link.table_name, link.column_name):
            continue
        by_table = grouped.setdefault(link.domain_id, {})
        by_table.setdefault(link.table_name, {}).setdefault(link.column_name, []).append(link)
    return References(grouped=grouped, hidden_count=hidden if disclosure == "count" else None)


#: The link table columns a reference is read from, in :class:`Link` order after its domain.
_READ = (
    "source_table",
    "source_column",
    "raw_value",
    "hub_key",
    "score",
    "rung",
    "rung_key_space",
)


def link_read_sql(entity_name: str, domain_id: str) -> str:
    """The governed statement reading entity ``entity_name``'s links in ``domain_id``'s link
    table, one :data:`_READ` row per link, as a reader's query names that table."""
    return _governed_read(
        entity_name, domain_id, _READ, reference_links(), ("source_table", "raw_value")
    )


#: The columns of an unmatched row a steward is shown.
UNMATCHED_READ = ("source_table", "source_column", "raw_value", "role", "hub_key", "score")


def unmatched_read_sql(entity_name: str, domain_id: str) -> str:
    """The governed statement reading a closed entity's unmatched rows in ``domain_id``'s link
    table, one :data:`UNMATCHED_READ` row each."""
    return _governed_read(
        entity_name,
        domain_id,
        UNMATCHED_READ,
        exp.EQ(this=exp.column("match"), expression=exp.Literal.string("unmatched")),
        UNMATCHED_READ[:3],
    )


def _governed_read(
    entity_name: str,
    domain_id: str,
    columns: Iterable[str],
    condition: exp.Expr,
    order: Iterable[str],
) -> str:
    """A reader's query of entity ``entity_name``'s rows of ``domain_id``'s link table."""
    from provisa.compiler.naming import domain_to_sql_name
    from provisa.entities.served import link_table

    return (
        exp.select(*(exp.column(c) for c in columns))
        .from_(exp.table_(link_table(domain_id).alias, db=domain_to_sql_name(domain_id)))
        .where(exp.EQ(this=exp.column("entity"), expression=exp.Literal.string(entity_name)))
        .where(condition)
        .order_by(*(exp.column(c) for c in order))
        .sql(dialect="postgres")
    )


def link_of(domain_id: str, row: Iterable) -> Link:
    """The link one :func:`link_read_sql` row of ``domain_id``'s link table holds."""
    table, column, raw, key, score, rung, space = row
    return Link(domain_id, table, column, raw, key, float(score), rung, space)
