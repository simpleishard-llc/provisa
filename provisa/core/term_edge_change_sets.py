# Copyright (c) 2026 Kenneth Stott
# Canary: c2d94a70-6e1b-4b35-97f8-3a05d8e6c417
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2281 (amended 2026-12-03, BULK ACCEPT and BULK ACCEPT UNDOES AS ONE): a steward accepts the
suggested term edge of many uncovered table relationships at once.

The suggestion of an uncovered relationship is the one term edge its kind proposes between the
terms its two tables ground (:func:`provisa.core.term_edge_proposals.proposed_edge`); relationships
proposing one edge are one mapping. :func:`preview` lists every mapping without making any;
:func:`accept` makes exactly those previewed, or refuses when the model has since changed, and
records them as one change set with who made it and when; :func:`undo` restores every mapping of a
change set in one action: an edge that was proposed is a proposal again, an edge that did not stand
is gone. A pair and type a steward rejected has no suggestion."""

# Requirements: REQ-2281

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import TYPE_CHECKING

from sqlalchemy import select, update

from provisa.core.relationship_consistency import Model, uncovered
from provisa.core.repositories import glossary
from provisa.core.schema_org import term_edge_change_sets
from provisa.core.term_edge_proposals import PROPOSED, REJECTED, proposed_edge

if TYPE_CHECKING:
    from provisa.core.database import Connection

Edge = tuple[int, int, str]


class ChangeSetRefused(ValueError):
    """A bulk accept or its undo refused, by ``code``."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class Mapping:
    """One mapping a bulk accept makes: the term edge confirmed, the relationships it covers and
    the edge's status before (None: no edge stood)."""

    edge: Edge
    relationships: tuple[str, ...]
    was: str | None


def preview(model: Model, relationships: Iterable[str]) -> tuple[list[Mapping], list[str]]:
    """The mappings accepting ``relationships`` makes, by edge, and those of them that have no
    suggestion: covered already, gone, or of a pair a steward rejected."""
    asked = set(relationships)
    open_ids = {rel_id for ids in uncovered(model).values() for rel_id in ids}
    standing = {(min(a, b), max(a, b), t): ((a, b, t), status) for a, b, t, status in model.edges}
    covers: dict[Edge, list[str]] = {}
    was: dict[Edge, str | None] = {}
    left: set[str] = set(asked)
    chosen: dict[tuple[int, int, str], Edge] = {}
    for rel in model.rels:
        rel_id = str(rel["id"])
        if rel_id not in asked or rel_id not in open_ids:
            continue
        terms = (
            model.class_terms[rel["source_table_id"]],
            model.class_terms[rel["target_table_id"]],
        )
        edge = proposed_edge(rel, terms)
        assert edge is not None  # an uncovered relationship's kind proposes one (uncovered)
        pair = (min(edge[0], edge[1]), max(edge[0], edge[1]), edge[2])
        # A pair of terms has one term edge of a type (rule 2): the one standing is the suggestion.
        held = standing.get(pair)
        if held is not None and held[1] == REJECTED:
            continue
        edge = chosen.setdefault(pair, edge if held is None else held[0])
        was[edge] = None if held is None else held[1]
        covers.setdefault(edge, []).append(rel_id)
        left.discard(rel_id)
    found = [Mapping(e, tuple(sorted(covers[e])), was[e]) for e in sorted(covers)]
    return found, sorted(left)


async def accept(
    conn: "Connection", mappings: list[Mapping], previewed: Iterable[Edge], *, by: str | None
) -> int:
    """Make ``mappings`` (:func:`preview` of the model now) when they are the ``previewed`` ones,
    as one change set; its id."""
    if not mappings:
        raise ChangeSetRefused("glossary.edge_set_empty", "no suggested term edge to accept")
    if {m.edge for m in mappings} != set(previewed):
        raise ChangeSetRefused(
            "glossary.edge_set_changed",
            "the suggested term edges changed since the preview; preview them again",
        )
    for m in mappings:
        if m.was == PROPOSED:
            await glossary.confirm_edge(conn, *m.edge)
        else:
            await glossary.add_edge(conn, *m.edge)
    return await conn.insert_returning(
        term_edge_change_sets,
        {
            "mappings": [
                {"edge": list(m.edge), "was": m.was, "relationships": list(m.relationships)}
                for m in mappings
            ],
            "made_by": by,
            "made_at": datetime.now(timezone.utc),
        },
        returning="id",
    )


async def undo(conn: "Connection", change_set_id: int, *, by: str | None) -> list[Edge]:
    """Restore every mapping change set ``change_set_id`` made, in one action; the edges restored.
    An edge no longer confirmed (rejected, retyped or removed since) is no longer this change
    set's, so it is left as its steward set it."""
    row = (
        await conn.execute_core(
            select(term_edge_change_sets).where(term_edge_change_sets.c.id == change_set_id)
        )
    ).fetchone()
    if row is None:
        raise ChangeSetRefused(
            "glossary.edge_set_not_found", f"no bulk accept {change_set_id} to undo"
        )
    claimed = await conn.execute_core(
        update(term_edge_change_sets)
        .where(
            (term_edge_change_sets.c.id == change_set_id)
            & term_edge_change_sets.c.undone_at.is_(None)
        )
        .values(undone_by=by, undone_at=datetime.now(timezone.utc))
    )
    if (claimed.rowcount or 0) == 0:
        raise ChangeSetRefused("glossary.edge_set_undone", "this bulk accept is already undone")
    confirmed = set(await glossary.term_edges(conn))
    restored: list[Edge] = []
    for m in row.mappings:
        a, b, rel_type = m["edge"]
        if (a, b, rel_type) not in confirmed:
            continue
        if m["was"] == PROPOSED:
            await glossary.unconfirm_edge(conn, a, b, rel_type)
        else:
            await glossary.remove_edge(conn, a, b, rel_type)
        restored.append((a, b, rel_type))
    return restored


async def latest(conn: "Connection") -> dict | None:
    """The latest bulk accept not undone: its id, who made it, when, and its mappings; None
    where there is none."""
    row = (
        await conn.execute_core(
            select(term_edge_change_sets)
            .where(term_edge_change_sets.c.undone_at.is_(None))
            .order_by(term_edge_change_sets.c.id.desc())
            .limit(1)
        )
    ).fetchone()
    if row is None:
        return None
    return {
        "id": row.id,
        "made_by": row.made_by,
        "made_at": row.made_at.isoformat(),
        "mappings": row.mappings,
    }
