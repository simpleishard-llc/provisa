# Copyright (c) 2026 Kenneth Stott
# Canary: 1b83d8a8-bb7c-4f2b-a2fa-fbdfaf10a8c0
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The ways a pattern of ``GRAPH_TABLE`` stands for tables and relationships of the graph
(REQ-2515).

A label may admit several tables, a relationship's name several relationships, and an edge written
with no arrow either direction, so a pattern stands for one join of tables for each way its elements
can be told: a :class:`Match`. No two ways find one match, so the rows of the pattern are the rows of
each way, one after the other.

What the standard says of a pattern of fixed length holds here:

- Every element that shares a variable is one element: its labels must all hold, and an edge
  written twice ties the nodes at its ends.
- Nothing keeps one edge from standing for two edge patterns: that is the match mode REPEATABLE
  ELEMENTS, which a statement that names none has.
- An arrow is matched along the relationship as it is registered, from its source to its target.

What an element may be is narrowed by its neighbours before any way is told (:func:`_steps`), so a
way begun is one that ends, but for a pattern that closes on itself; and the ways told at each edge
are held to ``graph.union_limit``, so a pattern that has none is no more work than one that has.
"""

# Requirements: REQ-2515

from __future__ import annotations

import itertools
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from typing import Any

import sqlglot.expressions as exp

from provisa.compiler.cte_utils import folded_identifier
from provisa.gql.label_map import RelationshipMapping
from provisa.gql.pgq.names import Kind, Names
from provisa.transpiler.graph_table import ANY, LEFT, RIGHT, GraphTableRefused
from provisa.transpiler.sqlglot_nodes import GraphEdge, GraphNode, GraphTable


@dataclass
class Hop:
    """One edge pattern: the edge's name, the node patterns to its left and right, its direction."""

    edge: str
    left: str
    right: str
    direction: str


@dataclass
class Pattern:
    """The elements of a statement's pattern by name: a variable's own (its text folded as SQL folds
    it), a pattern's with none one no variable can have (it holds a space). ``nodes`` and ``edges``
    hold what each one's labels admit, None where no occurrence names one."""

    nodes: dict[str, list[Kind] | None] = field(default_factory=dict)
    labelled: dict[str, list[Kind]] = field(default_factory=dict)
    edges: dict[str, list[RelationshipMapping] | None] = field(default_factory=dict)
    hops: list[Hop] = field(default_factory=list)
    conditions: list[exp.Expr] = field(default_factory=list)


@dataclass
class Edge:
    """An edge of a match: a relationship from the node ``source`` to the node ``target``."""

    relationship: RelationshipMapping
    source: str
    target: str


@dataclass
class Match:
    """One way a pattern matches. ``nodes``: what each node is a row of; ``same``: the node
    each node pattern's name stands for, two names one node where one edge written twice ends at
    both; ``no_loops``: the edges that do not run from a row to itself."""

    nodes: dict[str, Kind]
    edges: dict[str, Edge]
    same: dict[str, str]
    no_loops: list[str]

    def node(self, name: str) -> str:
        while self.same.get(name, name) != name:
            name = self.same[name]
        return name


def read(table: GraphTable, names: Names) -> Pattern:
    """The pattern ``table`` writes, each label resolved."""
    pattern = Pattern()
    unnamed = itertools.count(1)
    for path in table.expressions:
        said: list[str] = []
        for element in path.expressions:
            variable = element.args.get("this")
            name = f"element {next(unnamed)}" if variable is None else folded_identifier(variable)
            said.append(name)
            if element.args.get("where") is not None:
                pattern.conditions.append(element.args["where"])
            label = element.args.get("label")
            if isinstance(element, GraphNode):
                kinds = names.node_kinds(label)
                pattern.labelled.setdefault(name, []).extend(kinds or ())
                held = _held(pattern.nodes, name, kinds, pattern.edges)
                pattern.nodes[name] = held if held is None else names.both(*held)
            else:
                rels = _held(pattern.edges, name, names.relationships(label), pattern.nodes)
                pattern.edges[name] = (
                    rels if rels is None else [rm for rm in rels[0] if rm in rels[1]]
                )
        for i, element in enumerate(path.expressions):
            if isinstance(element, GraphEdge):
                pattern.hops.append(
                    Hop(said[i], said[i - 1], said[i + 1], element.text("direction"))
                )
    if table.args.get("where") is not None:
        pattern.conditions.append(table.args["where"])
    return pattern


def _held(
    held: dict[str, Any], name: str, admitted: list | None, others: dict[str, Any]
) -> tuple[list, list] | None:
    """What the occurrences of ``name`` read before admit and what one more does, which must both
    hold: every occurrence is the one element. None where neither names a label."""
    if name in others:
        raise GraphTableRefused(f"the variable {name} names a node and an edge")
    before = held.get(name)
    if before is None and admitted is None:
        return None
    first = admitted if before is None else before
    second = before if admitted is None else admitted
    assert first is not None and second is not None
    return first, second


@dataclass(frozen=True)
class Step:
    """One way an edge pattern alone may be told: ``relationship`` read along ``direction``, from a
    row of ``left`` to one of ``right``."""

    relationship: RelationshipMapping
    direction: str
    left: Kind
    right: Kind


def matches(pattern: Pattern, names: Names, limit: int) -> list[Match]:
    """Each way ``pattern`` matches, in one order; refused where more than ``limit`` are told on the
    way to them."""
    told = [Match({}, {}, {}, [])]
    for hop, steps in zip(pattern.hops, _steps(pattern, names), strict=True):
        told = _within(
            (
                found
                for match in told
                for step in steps
                if (found := _extended(names, match, hop, step)) is not None
            ),
            limit,
        )
    return _within((found for match in told for found in _alone(pattern, names, match)), limit)


def _within(told: Iterable[Match], limit: int) -> list[Match]:
    found = list(itertools.islice(told, limit + 1))
    if len(found) > limit:
        raise GraphTableRefused(
            f"its pattern can be read as more than {limit} joins, the limit graph.union_limit "
            "sets; name the labels of its nodes and edges"
        )
    return found


def _steps(pattern: Pattern, names: Names) -> list[list[Step]]:
    """The ways each edge pattern may be told, less those its neighbours leave no match for: a node
    is of one kind and a named edge one relationship in every edge pattern it stands in, whatever
    lies between. In a pattern that does not close on itself each one left is part of a match."""
    steps = [_of_hop(pattern, names, hop) for hop in pattern.hops]
    kinds: dict[str, set[Any]] = {}
    relationships: dict[str, set[Any]] = {}
    changed = True
    while changed:
        changed = False
        for i, hop in enumerate(pattern.hops):
            left = [
                s
                for s in steps[i]
                if s.left in kinds.get(hop.left, (s.left,))
                and s.right in kinds.get(hop.right, (s.right,))
                and id(s.relationship) in relationships.get(hop.edge, (id(s.relationship),))
            ]
            changed = changed or len(left) < len(steps[i])
            steps[i] = left
            for held, name, now in (
                (kinds, hop.left, {s.left for s in left}),
                (kinds, hop.right, {s.right for s in left}),
                (relationships, hop.edge, {id(s.relationship) for s in left}),
            ):
                if held.get(name) != now:
                    held[name] = now & held.get(name, now)
                    changed = True
    return steps


def _of_hop(pattern: Pattern, names: Names, hop: Hop) -> list[Step]:
    steps: list[Step] = []
    for relationship in _relationships(pattern, names, hop):
        for direction in (RIGHT, LEFT):
            if hop.direction not in (direction, ANY):
                continue
            ends = relationship.source_label, relationship.target_label
            left, right = (
                names.end(pattern.nodes[name], node_type)
                for name, node_type in zip(
                    (hop.left, hop.right), ends if direction == RIGHT else ends[::-1], strict=True
                )
            )
            if left is not None and right is not None:
                steps.append(Step(relationship, direction, left, right))
    return steps


def _relationships(pattern: Pattern, names: Names, hop: Hop) -> list[RelationshipMapping]:
    admitted = pattern.edges[hop.edge]
    if admitted is not None:
        return admitted
    ends = (pattern.nodes[hop.left], pattern.nodes[hop.right])
    return names.free_relationships(names.named_types(k for held in ends for k in held or ()))


def _extended(names: Names, match: Match, hop: Hop, step: Step) -> Match | None:
    """``match`` with the edge pattern ``hop`` told as ``step``; None where it cannot be."""
    taken = match.edges.get(hop.edge)
    if taken is not None and taken.relationship is not step.relationship:
        return None
    for name, kind in ((hop.left, step.left), (hop.right, step.right)):
        if names.meet(match.nodes.get(match.node(name), kind), kind) is None:
            return None
    found = Match(dict(match.nodes), dict(match.edges), dict(match.same), list(match.no_loops))
    for name, kind in ((hop.left, step.left), (hop.right, step.right)):
        node = found.node(name)
        met = names.meet(found.nodes.get(node, kind), kind)
        if met is None:  # one node at both ends of an edge between two tables
            return None
        found.nodes[node] = met
    source, target = (hop.left, hop.right) if step.direction == RIGHT else (hop.right, hop.left)
    if taken is None:
        found.edges[hop.edge] = Edge(step.relationship, source, target)
    elif not (
        _one(names, found, taken.source, source) and _one(names, found, taken.target, target)
    ):
        return None
    if hop.direction == ANY and step.direction == LEFT:
        # An edge from a node to itself, read either way, is one match.
        if found.node(source) == found.node(target):
            return None
        if step.relationship.source_label == step.relationship.target_label:
            found.no_loops.append(hop.edge)
    return found


def _one(names: Names, match: Match, name: str, other: str) -> bool:
    """Make the nodes ``name`` and ``other`` one node, where one row may be both."""
    kept, gone = match.node(name), match.node(other)
    if kept == gone:
        return True
    met = names.meet(match.nodes[kept], match.nodes[gone])
    if met is None:
        return False
    match.nodes[kept] = met
    match.same[gone] = kept
    del match.nodes[gone]
    return True


def _alone(pattern: Pattern, names: Names, match: Match) -> Iterator[Match]:
    """``match`` with each node no edge of the pattern touches of every kind it may be of."""
    alone = [n for n in pattern.nodes if match.node(n) not in match.nodes]
    options = [names.free_kinds() if (k := pattern.nodes[n]) is None else k for n in alone]
    for kinds in itertools.product(*options):
        yield Match(
            {**match.nodes, **dict(zip(alone, kinds, strict=True))},
            match.edges,
            match.same,
            match.no_loops,
        )
