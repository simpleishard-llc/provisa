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
"""

# Requirements: REQ-2281

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass


@dataclass(frozen=True)
class Link:
    """One link of an entity, as its domain's link table holds it."""

    domain_id: str
    table_name: str
    column_name: str
    raw_value: str
    hub_key: str
    score: float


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
