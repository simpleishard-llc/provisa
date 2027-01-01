# Copyright (c) 2027 Kenneth Stott
# Canary: fe400eb6-0fdc-44af-9d82-deef9fc105a9
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The junction tables of a role's relationships, for the writers of SQL (REQ-603, REQ-1586).

A junction is a relationship in the graph and no node of it, so what reads the graph's nodes never
names one. In SQL it is a table: a question about the pets that were adopted reads the adoptions,
each joined to its pet and its user on the junction's foreign keys, which the relationship
approves."""

# Requirements: REQ-603, REQ-1586

from __future__ import annotations

from collections.abc import Callable, Iterable
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from provisa.gql.label_map import CypherLabelMap


def junction_tables(
    tables: Iterable[Any], ctx: Any, label_map: "CypherLabelMap", domains: Iterable[str | None]
) -> list[Any]:
    """Those of ``tables`` (the role's, within its selection) in ``domains`` that a relationship
    goes through and that are no node of the graph."""
    through = {jm.via.table.table_id for jm in ctx.joins.values() if jm.via is not None}
    held = set(domains)
    return [
        t
        for t in tables
        if t.table_id in through and t.type_name not in label_map.nodes and t.domain_id in held
    ]


def junction_joins(
    table: Any, ctx: Any, named: Callable[[Any], str], scope: "frozenset[str] | None"
) -> list[str]:
    """The approved joins of the junction ``table`` to the two ends of each relationship through
    it, once each; none for a table no relationship goes through. ``named`` writes a table as FROM
    names it. ``scope`` (REQ-2253): no join to a table outside the selected domains."""
    from provisa.compiler.sql_rewrite import semantic_table_name
    from provisa.compiler.sql_types import key_list

    sources = {t.type_name: t for t in ctx.tables.values()}
    own = semantic_table_name(table)
    joins: dict[str, None] = {}
    for (source_type, _), jm in ctx.joins.items():
        if jm.via is None or jm.via.table.table_id != table.table_id:
            continue
        for end, key, columns in (
            (sources[source_type], jm.source_column, jm.via.source_columns),
            (jm.target, jm.target_column, jm.via.target_columns),
        ):
            if scope is not None and end.domain_id not in scope:
                continue
            name = semantic_table_name(end)
            on = " AND ".join(
                f"{own}.{column} = {name}.{of_end}"
                for column, of_end in zip(columns, key_list(key), strict=True)
            )
            joins[f"{named(end)} ON {on}"] = None
    return list(joins)


def ends_of(junctions: Iterable[str], label_map: "CypherLabelMap") -> set[str]:
    """The two ends (type names) of each relationship through one of ``junctions``: an API
    language reaches a junction's rows by following the relationship between them."""
    through = set(junctions)
    return {
        end
        for rel in label_map.relationships.values()
        if rel.via is not None and rel.via.type_name in through
        for end in (rel.source_label, rel.target_label)
    }
