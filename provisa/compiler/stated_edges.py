# Copyright (c) 2026 Kenneth Stott
# Canary: be34baec-2403-4de4-9e29-0bd11f11cd08
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Which roles read an entity edge type (REQ-2281 GOVERNANCE).

An entity edge relationship reaches its rows through its domain's edge table, whose rows a role
reads only as far as it reads the tables that state them. Its row names what states its edges
(:data:`STATED_BY`), and the per-role schema build serves it only to a role reading one of them
(:func:`junction_read`), so no surface built from the role's schema names a type whose every row
is withheld from the role. The entity map and the MCP tools list a type by the same rule
(:func:`states_to`, ``api._entity_edges.readable``)."""

# Requirements: REQ-2281, REQ-1586

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from typing import Any

from provisa.compiler.computed_expand import served_with
from provisa.security.column_rules import computed_served

#: The key of a generated edge relationship's row naming what states its edges: each
#: declaration's ``table_id`` and ``stated_columns``.
STATED_BY = "stated_by"


def states_to(column: Callable[[int, str], bool], stated: Mapping[str, Any]) -> bool:
    """Whether a reader served the columns ``column`` answers for (by table id and column name)
    reads the edges declaration ``stated`` (its ``table_id`` and ``stated_columns``) states: it is
    served every stating column, as the edge rows themselves are otherwise withheld
    (``entities.governance.edge_inputs``)."""
    return all(column(stated["table_id"], c) for c in stated["stated_columns"])


def junction_read(
    rel: Mapping[str, Any],
    table_lookup: Mapping[int, Any],
    tables: Iterable[Mapping[str, Any]],
    role_id: str,
) -> bool:
    """Whether role ``role_id`` reads the junction relationship ``rel`` reaches its rows through;
    True for one with none (REQ-1586). ``table_lookup``: the role's visible tables by id, each with
    its ``visible_columns``; ``tables``: the build's table rows. An entity edge relationship is
    read by a role served every stating column of one declaration."""
    via_id = rel.get("via_table_id")
    if not via_id:
        return True
    if via_id not in table_lookup:
        return False
    if STATED_BY not in rel:
        return True  # a registered junction: its own rows are the edges

    def served(table_id: int, column: str) -> bool:
        if table_id not in table_lookup:
            return False
        stored = {c["column_name"] for c in table_lookup[table_id].visible_columns}
        if column in stored:
            return True
        # REQ-2378: a computed column is joined on as a stored one, served with what it reads.
        row = next(t for t in tables if t["id"] == table_id)
        return column in served_with(row, stored) and all(
            computed_served(c, role_id) for c in row["computed_columns"] if c["name"] == column
        )

    return any(states_to(served, stated) for stated in rel[STATED_BY])
