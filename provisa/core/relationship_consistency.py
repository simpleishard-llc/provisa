# Copyright (c) 2026 SimpleIsHard LLC
# Canary: 5e2b7c41-9d38-4a60-b1f7-a3c86e0d2f95
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2281 rules 7 and 8 (CURRENT RULES, 2026-12-03): the consistency counts between table
relationships, the meaning graph and the instance graph, live with the model.

* UNCOVERED (:func:`uncovered`). A hierarchical table relationship between tables grounding
  two different approved terms (each table's class term) that no confirmed term edge of the type
  its kind proposes (:func:`provisa.core.term_edge_proposals.proposed_edge`) covers. A
  term edge between broader concepts (KIND_OF) covers their narrower terms. An identity
  relationship resolves, a lookup is never uncovered (REQ-2371) and a related one proposes no term
  edge, so none of the three is counted.
  Each is counted once, at its most specific pair (its two class terms), and summed for every
  pair of broader concepts (:func:`rolled_up`).
* IDENTITY ACROSS TERMS (:func:`identities_across_terms`, rule 9). An identity relationship
  between tables grounding two different approved terms, neither a kind of the other: the steward
  makes the two one term, makes one a kind of the other, or changes the relationship's kind.
* UNSTATED (:func:`unstated_edges`). A confirmed PART_OF term edge between approved terms, each
  grounded (itself or a narrower term), that no hierarchical table relationship states between
  their groundings. A RELATED_TO edge is a person's see-also, which no table relationship states.
* NO ENTITY EDGES (:func:`edges_without_entity_edges`). A confirmed PART_OF or RELATED_TO term
  edge between two entities' terms that no table relationship stating entity edges is behind: it
  draws no edge between records. A
  keyed entity is counted as keyed, never here (REQ-2281, amended 2026-12-03).
* WAITING ON APPROVAL (:func:`waiting_on_approval`). A relationship that would be counted as
  uncovered, or as an identity across terms, but one of its terms is a draft, not yet approved;
  and every proposed term edge.

Term edge direction is not compared: a pair of terms has one term edge of a type (rule 2), as the
proposals read it.
"""

# Requirements: REQ-2281, REQ-2371

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence, Set as AbstractSet
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from provisa.core.models import RelationKind
from provisa.core.term_edge_proposals import (
    CONFIRMED,
    PROPOSED,
    PROPOSED_TYPES,
    proposed_edge,
)

if TYPE_CHECKING:
    from provisa.core.database import Connection

#: The term edge type that a table relationship must state.
STATED_TYPE = "PART_OF"
#: The term edge types that a table relationship stating entity edges is looked for behind.
ENTITY_EDGE_TYPES = ("PART_OF", "RELATED_TO")

Pair = tuple[int, int]


def pair(a: int, b: int) -> Pair:
    """A pair of terms, unordered."""
    return (a, b) if a <= b else (b, a)


@dataclass(frozen=True)
class Model:
    """What the counts read. ``rels``: each relationship in service (``id``,
    ``source_table_id``, ``target_table_id``, ``cardinality``, ``relation_kind``,
    ``via_table_id``); ``class_terms``: each table's class term; ``statuses``: each term's status
    (``approved``, ``draft``, ...); ``edges``: every term edge as (from, to, type, status)."""

    rels: Sequence[Mapping[str, Any]]
    class_terms: Mapping[int, int]
    statuses: Mapping[int, str]
    edges: Sequence[tuple[int, int, str, str]] = field(default_factory=list)

    def closure(self, *, up: bool) -> dict[int, frozenset[int]]:
        """Each term and every term broader (``up``) or narrower than it by KIND_OF, itself
        included. An edge ``(a, b, KIND_OF)`` says a is a kind of b."""
        step: dict[int, set[int]] = {}
        for a, b, rel_type, _status in self.edges:
            if rel_type == "KIND_OF":
                frm, to = (a, b) if up else (b, a)
                step.setdefault(frm, set()).add(to)
        terms = set(self.statuses) | {t for e in self.edges for t in e[:2]}
        out: dict[int, frozenset[int]] = {}
        for term in terms:
            seen = {term}
            todo = [term]
            while todo:
                for nxt in step.get(todo.pop(), ()):
                    if nxt not in seen:
                        seen.add(nxt)
                        todo.append(nxt)
            out[term] = frozenset(seen)
        return out


def _edge_needed(rel: Mapping[str, Any], class_terms: Mapping[int, int]) -> tuple[Pair, str] | None:
    """The pair of class terms relationship ``rel`` relates and the term edge type its kind
    proposes; None when it is not counted (any kind but hierarchical, an ungrounded end, one term on
    both ends, or no edge proposed)."""
    if RelationKind(rel["relation_kind"]) is not RelationKind.hierarchical:
        return None
    source = class_terms.get(rel["source_table_id"])
    target = class_terms.get(rel["target_table_id"])
    if source is None or target is None or source == target:
        return None
    edge = proposed_edge(rel, (source, target))
    if edge is None:
        return None
    return pair(source, target), edge[2]


def _covers(edge: tuple[int, int], specific: Pair, up: Mapping[int, frozenset[int]]) -> bool:
    """Whether a term edge between ``edge``'s terms covers ``specific``'s pair: each of its terms
    is a term of the pair or broader, either way round."""
    x, y = edge
    a, b = specific
    up_a, up_b = up.get(a, frozenset({a})), up.get(b, frozenset({b}))
    return (x in up_a and y in up_b) or (x in up_b and y in up_a)


def _counted(model: Model) -> list[tuple[str, Pair, str]]:
    out = []
    for rel in model.rels:
        needed = _edge_needed(rel, model.class_terms)
        if needed is not None:
            out.append((str(rel["id"]), needed[0], needed[1]))
    return out


def uncovered(model: Model) -> dict[Pair, list[str]]:
    """Each most specific pair of approved terms with the relationships between their groundings
    that no confirmed term edge covers (see the module docstring), ids sorted."""
    up = model.closure(up=True)
    confirmed: dict[str, list[tuple[int, int]]] = {}
    for a, b, rel_type, status in model.edges:
        if status == CONFIRMED:
            confirmed.setdefault(rel_type, []).append((a, b))
    out: dict[Pair, list[str]] = {}
    for rel_id, specific, rel_type in _counted(model):
        if any(model.statuses.get(t) != "approved" for t in specific):
            continue
        if any(_covers(e, specific, up) for e in confirmed.get(rel_type, ())):
            continue
        out.setdefault(specific, []).append(rel_id)
    return {p: sorted(ids) for p, ids in sorted(out.items())}


def _across_terms(model: Model) -> list[tuple[str, Pair]]:
    """Each identity relationship with the class terms of its source and target tables, where
    they differ and neither is a kind of the other, whatever the terms' statuses."""
    up = model.closure(up=True)
    out = []
    for rel in model.rels:
        if RelationKind(rel["relation_kind"]) is not RelationKind.identity:
            continue
        source = model.class_terms.get(rel["source_table_id"])
        target = model.class_terms.get(rel["target_table_id"])
        if source is None or target is None:
            continue
        if target in up.get(source, {source}) or source in up.get(target, {target}):
            continue
        out.append((str(rel["id"]), (source, target)))
    return out


def identities_across_terms(model: Model) -> list[tuple[str, Pair]]:
    """REQ-2281 rule 9: each identity relationship between tables grounding two different approved
    terms, neither a kind of the other, with its source's and its target's term, by id."""
    return sorted(
        (rel_id, terms)
        for rel_id, terms in _across_terms(model)
        if all(model.statuses.get(t) == "approved" for t in terms)
    )


def rolled_up(
    counted: Mapping[Pair, Iterable[str]], up: Mapping[int, frozenset[int]]
) -> dict[Pair, list[str]]:
    """Each pair of terms with the relationships counted at its own pair or at any pair of
    narrower terms (rule 8: summed for broader concepts), each relationship once per pair."""
    out: dict[Pair, set[str]] = {}
    for (a, b), ids in counted.items():
        for x in up.get(a, frozenset({a})):
            for y in up.get(b, frozenset({b})):
                out.setdefault(pair(x, y), set()).update(ids)
    return {p: sorted(ids) for p, ids in sorted(out.items())}


def waiting_on_approval(model: Model) -> dict[str, list[int]]:
    """The relationships that would be counted as uncovered, or listed as an identity across
    terms, but one of their terms is a draft, not yet approved, by id, sorted: each with its draft
    class terms, of its source and target table, sorted."""
    held = ("approved", "draft")
    counted = [(rel_id, specific) for rel_id, specific, _type in _counted(model)]
    return {
        rel_id: drafts
        for rel_id, specific in sorted([*counted, *_across_terms(model)])
        if all(model.statuses.get(t) in held for t in specific)
        and (drafts := sorted({t for t in specific if model.statuses.get(t) == "draft"}))
    }


def proposed_edges(model: Model) -> list[tuple[int, int, str]]:
    """Every term edge proposed by a table relationship's kind, waiting on a steward. A stored
    proposal of a type no kind proposes is none: the next derivation removes it
    (``glossary.propose_term_edges``)."""
    return sorted(
        (a, b, t) for a, b, t, status in model.edges if status == PROPOSED and t in PROPOSED_TYPES
    )


def _stating(model: Model) -> list[tuple[Pair, str]]:
    """Each pair of class terms a hierarchical relationship relates (one term on both ends
    included) with the term edge type its kind proposes."""
    out = []
    for rel in model.rels:
        if RelationKind(rel["relation_kind"]) is not RelationKind.hierarchical:
            continue
        source = model.class_terms.get(rel["source_table_id"])
        target = model.class_terms.get(rel["target_table_id"])
        if source is None or target is None:
            continue
        edge = proposed_edge(rel, (source, target))
        if edge is not None:
            out.append((pair(source, target), edge[2]))
    return out


def unstated_edges(model: Model) -> list[tuple[int, int, str]]:
    """The confirmed PART_OF term edges between approved, grounded terms that no table relationship
    states (see the module docstring), sorted."""
    up = model.closure(up=True)
    down = model.closure(up=False)
    grounded = set(model.class_terms.values())
    stating = _stating(model)
    out = []
    for a, b, rel_type, status in model.edges:
        if status != CONFIRMED or rel_type != STATED_TYPE:
            continue
        if any(model.statuses.get(t) != "approved" for t in (a, b)):
            continue
        if not all(down.get(t, frozenset({t})) & grounded for t in (a, b)):
            continue
        if not any(t == rel_type and _covers((a, b), p, up) for p, t in stating):
            out.append((a, b, rel_type))
    return sorted(out)


def edges_without_entity_edges(
    edges: Iterable[tuple[int, int, str, str]],
    entity_kinds: Mapping[int, str],
    stated: AbstractSet[tuple[int, int, str]],
) -> list[tuple[int, int, str]]:
    """The confirmed PART_OF and RELATED_TO term edges between two resolved entities' terms
    (``entity_kinds``: each entity's term and its kind, resolved or keyed) that are not in
    ``stated``, the term edges between the terms of some table relationship's entity edges, sorted. An edge
    touching a keyed entity is never listed: keyed entities are counted as keyed."""
    out = []
    for a, b, rel_type, status in edges:
        if status != CONFIRMED or rel_type not in ENTITY_EDGE_TYPES:
            continue
        if entity_kinds.get(a) != "resolved" or entity_kinds.get(b) != "resolved":
            continue
        if (a, b, rel_type) not in stated:
            out.append((a, b, rel_type))
    return sorted(out)


def term_counts(
    term_id: int, model: Model, uncovered_pairs: Mapping[Pair, list[str]]
) -> dict[int, list[str]]:
    """REQ-2281 rule 8: for the term edge list of ``term_id``, each other term with the uncovered
    relationships between the two (rolled up): the terms the uncovered relationships under this
    term (it or narrower) reach, and the terms it has an edge with. Terms with none are left out."""
    up = model.closure(up=True)
    down = model.closure(up=False).get(term_id, frozenset({term_id}))
    partners: set[int] = set()
    for a, b in uncovered_pairs:
        if a in down:
            partners.add(b)
        if b in down:
            partners.add(a)
    for a, b, _type, _status in model.edges:
        if a == term_id:
            partners.add(b)
        if b == term_id:
            partners.add(a)
    rolled = rolled_up(uncovered_pairs, up)
    out = {}
    for other in sorted(partners):
        ids = rolled.get(pair(term_id, other), [])
        if ids:
            out[other] = ids
    return out


async def load_model(conn: "Connection") -> Model:
    """The :class:`Model` as the control plane holds it: every relationship in service, each
    table's class term, each term's status and every term edge."""
    from sqlalchemy import select

    from provisa.core.repositories.glossary import term_statuses
    from provisa.core.schema_org import glossary_term_edges as e, registered_tables, relationships

    rels = [
        dict(r._mapping)
        for r in (
            await conn.execute_core(
                select(
                    relationships.c.id,
                    relationships.c.source_table_id,
                    relationships.c.target_table_id,
                    relationships.c.cardinality,
                    relationships.c.relation_kind,
                    relationships.c.via_table_id,
                )
                .where(relationships.c.retired.is_(False))
                .order_by(relationships.c.id)
            )
        ).fetchall()
    ]
    class_terms = {
        r.id: r.class_term_id
        for r in (
            await conn.execute_core(
                select(registered_tables.c.id, registered_tables.c.class_term_id).where(
                    registered_tables.c.class_term_id.is_not(None)
                )
            )
        ).fetchall()
    }
    edges = [
        (r.from_term_id, r.to_term_id, r.rel_type, r.status)
        for r in (
            await conn.execute_core(
                select(e.c.from_term_id, e.c.to_term_id, e.c.rel_type, e.c.status).order_by(e.c.id)
            )
        ).fetchall()
    ]
    return Model(rels, class_terms, await term_statuses(conn), edges)


async def term_names(conn: "Connection") -> dict[int, str]:
    """Every term's name, by id."""
    from sqlalchemy import select

    from provisa.core.schema_org import glossary_terms

    rows = await conn.execute_core(select(glossary_terms.c.id, glossary_terms.c.name))
    return {r.id: r.name for r in rows.fetchall()}
