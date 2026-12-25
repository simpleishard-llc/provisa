# Copyright (c) 2026 Kenneth Stott
# Canary: 3b9f54a6-4aaa-4e86-86d1-2fb3efae227d
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Which write is governed and which ephemeral (REQ-2176).

The governing rule: a governed model write needs an exact, unambiguous target -- one model table
(and for a relationship one registered junction) -- and nothing else. A CREATE of a node naming
exactly one model table and no free label is a governed row write; any other node (a free label,
no label, or two model tables) is an ephemeral node carrying every label given. A CREATE of
governed parts alone is the governed write it is today; one mixing both splits, each part on its
own path, as the parts written as statements of their own would be. A label resolves as the model's (a
``Domain:Table`` pair, or a table label) before the session's; a domain label otherwise is
refused, since domains are sealed.

An ephemeral node's anchor -- the table holding its properties -- is the first of its labels
naming an existing ephemeral anchor, else the first free label (which creates it), else the
session's default anchor. Only ephemeral tables anchor.
"""

# Requirements: REQ-2176, REQ-661, REQ-572

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from provisa.cypher.parser import CypherParseError
from provisa.ephemeral.pattern import CreatePattern
from provisa.ephemeral.store import Graph


@dataclass(frozen=True)
class Labels:
    """A node pattern's labels, resolved: the model nodes they name (type names), and the
    labels that are not the model's, in the order written."""

    models: tuple[str, ...]
    free: tuple[str, ...]
    written: tuple[str, ...]

    @property
    def exact(self) -> bool:
        """Whether these name one model table and nothing else -- the governed write's target."""
        return len(self.models) == 1 and not self.free

    @property
    def keys(self) -> tuple[str, ...]:
        """The labels a node of these carries, as the session holds them: a model label as its
        node's type name, a free one as written."""
        return self.models + self.free


def _domain(label_map: Any, label: str) -> str | None:
    canonical = label_map.canonical_label(label)
    return canonical if canonical in label_map.domains else None


def _model_node(label_map: Any, label: str) -> str | None:
    """The model node a single label names: a node's own key or its unique table label."""
    canonical = label_map.canonical_label(label)
    if canonical in label_map.nodes:
        return canonical
    named = label_map.nodes_by_table.get(canonical, [])
    return named[0] if len(named) == 1 else None


def resolve(labels: list[str], label_map: Any) -> Labels:
    """Resolve a written node pattern's labels against the model (``label_map``, the role's).

    Labels naming two model tables are not refused: no single model row can be both, so such a
    node is the session's, carrying both (REQ-2176)."""
    written = tuple(labels)
    models: list[str] = []
    rest = labels
    domain = _domain(label_map, labels[0]) if labels else None
    if domain is not None:
        table = labels[1] if len(labels) > 1 else None
        in_domain = [
            t
            for t in label_map.domains[domain]
            if table is not None and label_map.nodes[t].table_label == table
        ]
        if len(in_domain) != 1:
            raise CypherParseError(
                f"{labels[0]} is a domain: a node of it is written as {labels[0]}:<Table>, one of "
                f"its tables (domains are sealed)"
            )
        models.append(in_domain[0])
        rest = labels[2:]
    free: list[str] = []
    for label in rest:
        node = _model_node(label_map, label)
        if node is None:
            free.append(label)
        elif node not in models:
            models.append(node)
    return Labels(tuple(models), tuple(free), written)


@dataclass(frozen=True)
class Created:
    """A node a CREATE makes: its pattern's index, its labels, and its anchor table's label
    (None for the session's default anchor)."""

    index: int
    labels: Labels
    anchor: str | None

    @property
    def governed(self) -> bool:
        """Whether it is a governed row: it names one model table and nothing else."""
        return self.labels.exact


@dataclass(frozen=True)
class CreateKind:
    """Whether a CREATE is wholly the governed model write, each node it makes, and whether
    each of its relationships is governed. A CREATE that is not wholly governed splits: each
    governed part takes the governed path, the rest the session's."""

    governed: bool
    created: tuple[Created, ...]
    rels_governed: tuple[bool, ...] = ()


def of_session(labels: tuple[str, ...], label_map: Any, graph: Graph) -> bool:
    """Whether every node a MATCH of ``labels`` finds is one of the session's own: one of them is
    a label the session made, and it tags no model row with it."""
    return any(
        label in graph.labels
        and not graph.tag_types.get(label)
        and _domain(label_map, label) is None
        and label_map.canonical_label(label) not in label_map.nodes
        and label_map.canonical_label(label) not in label_map.nodes_by_table
        for label in labels
    )


def classify_create(
    pattern: CreatePattern, bound: dict[str, tuple[str, ...]], label_map: Any, graph: Graph
) -> CreateKind:
    """The governing rule for a CREATE's ``pattern`` (``bound``: the variables its leading
    clauses bind, which it reaches back to rather than creates, each with its node's labels --
    pattern.bound_by). A relationship is governed when it is the model's (a registered junction's
    row, REQ-665) between governed ends: a node the statement matched, unless it is the session's
    own, or a governed row it makes. One of a model type's name with an end of the session's is
    the session's."""
    created: list[Created] = []
    named: set[str] = set(bound)
    made: dict[str, Created] = {}
    ends: list[bool] = []
    for i, node in enumerate(pattern.nodes):
        if node.variable is not None and node.variable in named:
            if node.labels or node.properties or node.has_map:
                raise CypherParseError(
                    f"Variable `{node.variable}` already declared: a CREATE cannot give it "
                    f"labels or properties"
                )
            ends.append(
                made[node.variable].governed
                if node.variable in made
                else not of_session(bound[node.variable], label_map, graph)
            )
            continue
        if node.variable is not None:
            named.add(node.variable)
        labels = resolve(node.labels, label_map)
        c = Created(i, labels, _anchor(labels, graph))
        created.append(c)
        if node.variable is not None:
            made[node.variable] = c
        ends.append(c.governed)
    rels = tuple(
        _model_type(label_map, r.rel_type) and ends[r.source] and ends[r.target]
        for r in pattern.rels
    )
    governed = all(c.governed for c in created) and all(rels)
    return CreateKind(governed, tuple(created), rels)


def _model_type(label_map: Any, rel_type: str) -> bool:
    return rel_type in label_map.aliases or rel_type in label_map.relationships


def _anchor(labels: Labels, graph: Graph) -> str | None:
    for label in labels.free:
        if label in graph.anchors:
            return label
    return labels.free[0] if labels.free else None
