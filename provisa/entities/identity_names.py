# Copyright (c) 2026 SimpleIsHard LLC
# Canary: a7d41c92-3e5b-4f08-96c1-5b0e8f27d3a6
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2281 (amended 2026-12-01): an identity relationship whose ends' names consistently disagree
is a likely wrong kind, listed among the suspicious relationships on Context Health.

Each identity relationship, confirmed or suggested, whose two tables each hold a column a steward
confirmed as an entity's name is checked: the names of the rows it joins, each normalized by the
name rules (:data:`provisa.entities.normalize.NAME_RULES`), are compared over its first
:data:`COMPARED` pairs of names. A joined row agrees when some name of one end is near some name of
the other (above the ``far`` band of :mod:`provisa.entities.weights`). The names consistently
disagree when at least :data:`LEAST_DISAGREEING` joined values disagree and they outnumber those that
agree. An end with no name grounding has no name to compare, so nothing is checked.
"""

# Requirements: REQ-2281, REQ-2371, REQ-913

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from sqlalchemy import select
from sqlglot import exp

from provisa.core.models import RelationKind
from provisa.core.relationship_checks import (
    IDENTITY_NAMES_DISAGREE,
    SAMPLE,
    Check,
    End,
    Suspicious,
)
from provisa.core.schema_org import entity_groundings, glossary_term_refs
from provisa.entities import sql_tree as st
from provisa.entities.normalize import NAME_RULES, normalize_expr
from provisa.entities.weights import NEAR_BANDS, near_band, similarity

if TYPE_CHECKING:
    from provisa.core.database import Connection

#: How many joined pairs of rows are compared, the first by the value that joins them.
COMPARED = 1000
#: One disagreeing pair is not consistent: at least this many joined values disagree.
LEAST_DISAGREEING = 2
#: The band of names that do not agree.
_FAR = NEAR_BANDS[-1][0]


@dataclass(frozen=True)
class NameCheck(Check):
    """A names check: ``ends`` are the two joined columns, then the source table's name columns
    (``source_names`` of them), then the target table's."""

    source_names: int = 0


def plan(
    rels: Iterable[Mapping[str, Any]], names: Mapping[int, tuple[str, ...]]
) -> list[NameCheck]:
    """The check of each identity relationship of ``rels`` whose two tables each have a name
    column (``names``: each table's)."""
    out: list[NameCheck] = []
    for rel in rels:
        source, target = rel["source_table_id"], rel["target_table_id"]
        # A composite key joins on a list of columns, checked by no data check.
        if "," in rel["source_column"] or "," in rel["target_column"]:
            continue
        if source not in names or target not in names:
            continue
        ends = (
            End(source, rel["source_column"]),
            End(target, rel["target_column"]),
            *(End(source, c) for c in names[source]),
            *(End(target, c) for c in names[target]),
        )
        out.append(
            NameCheck(rel["id"], IDENTITY_NAMES_DISAGREE, ends, source_names=len(names[source]))
        )
    return out


async def planned(conn: "Connection") -> list[NameCheck]:
    """Every names check the control plane asks."""
    from provisa.entities.groundings import _column_relationships

    g, refs = entity_groundings.c, glossary_term_refs.c
    rows = (
        await conn.execute_core(
            select(g.table_id, g.column_name)
            # A role is the grounding's to the term it was confirmed for, and lapses when the
            # column is grounded elsewhere.
            .join(
                glossary_term_refs,
                (refs.table_id == g.table_id)
                & (refs.column_name == g.column_name)
                & (refs.term_id == g.term_id),
            )
            .where(g.role == "name")
            .distinct()
            .order_by(g.table_id, g.column_name)
        )
    ).fetchall()
    names: dict[int, tuple[str, ...]] = {}
    for r in rows:
        names[r.table_id] = (*names.get(r.table_id, ()), r.column_name)
    return plan(await _column_relationships(conn, RelationKind.identity), names)


def statement(check: NameCheck, relations: Mapping[int, str], columns: Mapping[End, str]) -> str:
    """``check``'s statement: the value joining each pair of rows, then each name of both ends, as
    written and as it is compared. Built as a tree and rendered once in PostgreSQL, the dialect
    the governed pipeline reads (REQ-913)."""
    source, target, *named = check.ends

    def column(alias: str, end: End) -> exp.Column:
        return st.col(columns[end], alias, quoted=True)

    def table(end: End, alias: str) -> exp.Table:
        # ``relations`` gives each table's quoted published name.
        return st.table_as(exp.to_table(relations[end.table_id], dialect="postgres"), alias)

    selected: list[exp.Expr] = [column("s", source)]
    for i, end in enumerate(named):
        alias = "s" if i < check.source_names else "t"
        selected += [column(alias, end), normalize_expr(column(alias, end), NAME_RULES)]
    joined = st.join(table(target, "t"), st.eq(column("t", target), column("s", source)))
    read = st.ordered(st.query(selected, table(source, "s"), joins=[joined]), [column("s", source)])
    return read.limit(COMPARED, copy=False).sql(dialect="postgres")


def findings(check: NameCheck, rows: list[tuple]) -> Suspicious | None:
    """What ``check``'s statement's ``rows`` find: the joined values whose names disagree, counted
    and the first named, when they consistently do; None when they do not. A pair of rows either
    of which has no name compares nothing."""
    agreed: dict[Any, bool] = {}
    shown: dict[Any, tuple[str, str]] = {}
    split = check.source_names
    for joined, *values in rows:
        named = [
            (str(values[i]), str(values[i + 1]), i // 2 < split)
            for i in range(0, len(values), 2)
            if values[i + 1] is not None
        ]
        ours = [(raw, norm) for raw, norm, of_source in named if of_source]
        theirs = [(raw, norm) for raw, norm, of_source in named if not of_source]
        if not ours or not theirs:
            continue
        near = any(near_band(similarity(a, b))[0] != _FAR for _, a in ours for _, b in theirs)
        agreed[joined] = agreed.get(joined, False) or near
        shown.setdefault(joined, (ours[0][0], theirs[0][0]))
    disagreeing = [j for j, agrees in agreed.items() if not agrees]
    if len(disagreeing) < LEAST_DISAGREEING or 2 * len(disagreeing) <= len(agreed):
        return None
    return Suspicious(
        check.check,
        (check.relationship,),
        count=len(disagreeing),
        sample=tuple(shown[j] for j in disagreeing[:SAMPLE]),
    )
