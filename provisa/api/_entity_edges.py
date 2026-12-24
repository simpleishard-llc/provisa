# Copyright (c) 2026 Kenneth Stott
# Canary: 7b1f3d58-2c94-4e6a-a0d7-5e83c91b46f2
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2281 rule 4 (amended 2026-12-03, EDGE SHAPE PER SOURCE): what an entity edge comes from, and
a junction-backed one's attributes.

An edge names the declaration that stated it (``source_ref``) and its row (``source_row``). A
junction row's columns other than its two ends -- a fact's measures, an order line's quantity and
its other keys -- are the edge's attributes, named by table and column, less the technical ones.
They are computed when read, from the junction table through the governed pipeline as the reader's
role, and never stored: a column the role is not served is not among them, a masked one is masked,
and a row a row rule withholds gives none. A direct relationship's edge has none."""

# Requirements: REQ-2281

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import TYPE_CHECKING, Any, cast

from sqlglot import exp

from provisa.entities.graph import row_expr

if TYPE_CHECKING:
    from provisa.api.admin.read_rights import DependentsReader
    from provisa.core.database import Connection

#: The most edges one request describes (the instance graph lists a page at a time).
EDGES_READ = 100


def readable(reader: "DependentsReader", rows: Iterable[Mapping[str, Any]]) -> list[dict]:
    """The declarations among ``rows`` (``mention_edges.stating`` rows) whose edges ``reader`` may
    read: those stated by a table it is served every stating column of, as the rows themselves are
    withheld (``governance.edge_inputs``)."""
    return [
        dict(r) for r in rows if all(reader.column(r["table_id"], c) for c in r["stated_columns"])
    ]


def attribute_columns(
    stated: Mapping[str, Any], exposed: Mapping[str, str], technical: Iterable[tuple[int, str]]
) -> list[str]:
    """The columns of junction table ``stated`` (an ``edge_derivation.stating_rows`` row) that are
    its edges' attributes, among those ``exposed`` to the reader."""
    ends = {stated["near_column"], stated["source_column"], stated["kind_column"]}
    left_out = {c for t, c in technical if t == stated["table_id"]}
    return sorted(c for c in exposed if c not in ends and c not in left_out)


def attributes_sql(
    stated: Mapping[str, Any],
    relation: str,
    exposed: Mapping[str, str],
    columns: Iterable[str],
    rows: Iterable[str],
) -> str:
    """The governed read of ``columns`` of the junction ``rows`` (each a ``source_row``), each
    after its own ``source_row``."""
    at = row_expr(stated["stated_columns"], lambda c: exposed[c])
    return (
        exp.select(
            exp.alias_(at, "source_row"),
            *(exp.column(exposed[c], quoted=True) for c in columns),
        )
        .from_(exp.to_table(relation, dialect="postgres"))
        .where(
            exp.In(
                this=exp.Paren(this=at.copy()),
                expressions=[exp.Literal.string(r) for r in sorted(set(rows))],
            )
        )
        .sql(dialect="postgres")
    )


async def describe(
    state: Any, edges: list[dict[str, str]], role: str, allowed: "Iterable[str] | None"
) -> list[dict]:
    """Each of ``edges`` (its ``source_ref`` and ``source_row``) with the table relationship it
    comes from and its attributes as ``role`` reads them: one set per junction row it stands for.
    An edge no table relationship in a domain of ``allowed`` (None: every one) states -- a
    mention's, or one of a domain the caller does not reach -- names none."""
    from provisa.api.mcp.entity_tools import _governed
    from provisa.core.column_coverage import technical_columns
    from provisa.discovery.gather import _published_as
    from provisa.entities.edge_derivation import stating_relationships

    reached = None if allowed is None else set(allowed)
    async with state.model_db.acquire() as acquired:
        conn = cast("Connection", acquired)
        stating = {
            f"{r['table_name']}#{r['id']}": r
            for r in await stating_relationships(conn)
            if reached is None or r["domain_id"] in reached
        }
        technical = await technical_columns(conn)
    asked: dict[str, set[str]] = {}
    for e in edges:
        found = stating.get(e["source_ref"])
        if found is not None and found["near_column"] is not None:
            asked.setdefault(e["source_ref"], set()).add(e["source_row"])
    read: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for ref, rows in sorted(asked.items()):
        stated = stating[ref]
        published = _published_as(state, role, stated["table_id"])
        if published is None or not set(stated["stated_columns"]) <= set(published[1]):
            continue  # the role is not served what the edges are read by, so it reads no edge
        relation, exposed = published
        columns = attribute_columns(stated, exposed, technical)
        if not columns:
            continue
        for source_row, *values in await _governed(
            attributes_sql(stated, relation, exposed, columns, rows), role
        ):
            named = {f"{stated['table_name']}.{c}": v for c, v in zip(columns, values, strict=True)}
            read.setdefault((ref, source_row), []).append(named)
    out = []
    for e in edges:
        found = stating.get(e["source_ref"])
        out.append(
            {
                "relationship_id": None if found is None else found["relationship_id"],
                "relationship": None if found is None else found["edge_type"],
                "attributes": read.get((e["source_ref"], e["source_row"]), []),
            }
        )
    return out
