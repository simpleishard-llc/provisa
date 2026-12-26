# Copyright (c) 2026 Kenneth Stott
# Canary: 360d1f07-6c33-4924-9c6e-f1da88b84f7e
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2281 rule 2 (THE KIND DECIDES THE TERM EDGE) and REQ-2371: the term edges table
relationships propose.

A table relationship between two tables grounded to different approved terms (each table's class
term) proposes one term edge whose type follows from the relationship's kind alone:

* lookup proposes VALID_VALUE_OF, from the referenced (one) side's term -- the value -- to the
  referencing side's;
* hierarchical proposes PART_OF, from the child's term to the parent's, the parent being the one
  side by cardinality (:func:`provisa.core.models.hierarchy_parent_end`);
* related proposes none (THE GLOSSARY SAYS WHAT THINGS MEAN, THE TABLES SAY HOW THEY CONNECT): the
  term's page lists the table relationship itself, by its own name;
* identity proposes none (it resolves).

However many table relationships state it, a pair of terms has one term edge of a type: a pair
already holding an edge of that type (either direction, proposed, confirmed or rejected) gets no
new proposal. A steward confirms a proposal and never picks its type, or rejects it: a rejected
edge stays, so the pair and type are never proposed again, and is read nowhere but the term's
rejected list, from which a steward restores it to a proposal.
"""

# Requirements: REQ-2281, REQ-2371

from __future__ import annotations

from collections.abc import Iterable, Mapping, Set as AbstractSet
from typing import Any

from provisa.core.models import Cardinality, RelationKind, hierarchy_parent_end

#: REQ-2281 rule 2: the term edge type each relationship kind proposes (related and identity
#: propose none).
KIND_TERM_EDGE: dict[RelationKind, str] = {
    RelationKind.lookup: "VALID_VALUE_OF",
    RelationKind.hierarchical: "PART_OF",
}

#: The term edge types some relationship kind proposes.
PROPOSED_TYPES: frozenset[str] = frozenset(KIND_TERM_EDGE.values())

#: A term edge's state (REQ-2281 rule 2): proposed by a table relationship's kind, confirmed by a
#: steward (every edge a person states is confirmed), or rejected by a steward -- kept so the kind
#: never proposes it again, and read nowhere but the rejected list.
PROPOSED, CONFIRMED, REJECTED = "proposed", "confirmed", "rejected"
TERM_EDGE_STATUSES = (PROPOSED, CONFIRMED, REJECTED)


def _one_end(cardinality: str, *, junction: bool) -> str:
    """The end of a lookup holding the value, ``"source"`` or ``"target"``: the one side by
    cardinality, the referenced (target) end of a one-to-one or a junction-backed lookup."""
    if junction or Cardinality(cardinality) is not Cardinality.one_to_many:
        return "target"
    return "source"


def proposed_edge(rel: Mapping[str, Any], terms: tuple[int, int]) -> tuple[int, int, str] | None:
    """The term edge relationship ``rel`` proposes between its source table's term and its target
    table's (``terms``), as (from term, to term, type); None for a related or identity
    relationship, one with no kind, or a one-to-one hierarchical one (refused, REQ-2371)."""
    if rel["relation_kind"] is None:
        return None
    kind = RelationKind(rel["relation_kind"])
    rel_type = KIND_TERM_EDGE.get(kind)
    if rel_type is None:
        return None
    junction = rel.get("via_table_id") is not None
    source, target = terms
    if kind is RelationKind.hierarchical:
        if not junction and Cardinality(rel["cardinality"]) is Cardinality.one_to_one:
            return None
        # From the child to the parent.
        parent = hierarchy_parent_end(rel["cardinality"], junction=junction)
        return (source, target, rel_type) if parent == "target" else (target, source, rel_type)
    # From the value (the one side) to the term it describes.
    value = _one_end(rel["cardinality"], junction=junction)
    return (target, source, rel_type) if value == "target" else (source, target, rel_type)


def proposals(
    rels: Iterable[Mapping[str, Any]],
    class_terms: Mapping[int, int],
    approved: AbstractSet[int],
    existing: Iterable[tuple[int, int, str]],
) -> list[tuple[int, int, str]]:
    """The term edges ``rels`` propose that no edge states yet, sorted. ``class_terms``: each
    table's class term (table id -> term id); ``approved``: the approved terms; ``existing``: every
    term edge, proposed, confirmed or rejected, as (from, to, type)."""
    held = {(min(a, b), max(a, b), t) for a, b, t in existing}
    out: dict[tuple[int, int, str], tuple[int, int, str]] = {}
    for rel in rels:
        source = class_terms.get(rel["source_table_id"])
        target = class_terms.get(rel["target_table_id"])
        if source is None or target is None or source == target:
            continue
        if source not in approved or target not in approved:
            continue
        edge = proposed_edge(rel, (source, target))
        if edge is None:
            continue
        a, b, t = edge
        pair = (min(a, b), max(a, b), t)
        if pair in held or pair in out:
            continue
        out[pair] = edge
    return sorted(out.values())
