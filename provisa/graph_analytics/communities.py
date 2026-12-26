# Copyright (c) 2026 Kenneth Stott
# Canary: f9b7f161-e2c3-4f37-bd7b-99b85ef3278c
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Communities of a projection (REQ-2448): Louvain, Leiden and label propagation.

Louvain and Leiden share one step, moving each node to the community of a neighbour that raises
modularity most, and one graph, the communities of a level joined by the relationships between
them. networkx has no Leiden, and its Louvain takes no ``maxIterations``. A relationship counts in
its own direction: on an undirected projection, which holds each both ways, this is the
modularity Neo4j answers, and on a directed one Leicht and Newman's (networkx's).

Every node is visited in the projection's order and a tie goes to the community met first, so an
answer is the same on every worker.
"""

# Requirements: REQ-2448

from __future__ import annotations

import math
import random
from collections import Counter
from dataclasses import dataclass

import networkx as nx


@dataclass(frozen=True)
class Communities:
    """The communities of each level, the last the answer, and each level's modularity."""

    levels: list[list[set[int]]]
    modularities: list[float]
    did_converge: bool


@dataclass(frozen=True)
class Propagated:
    """Each node's label, and the run that reached it."""

    labels: dict[int, int]
    ran_iterations: int
    did_converge: bool


class _Level:
    """The graph of one level: its nodes numbered from 0, each standing for ``members``."""

    def __init__(self, members: list[set[int]], links: dict[tuple[int, int], float]) -> None:
        self.members = members
        self.total = sum(links.values())
        self.leaving = [0.0] * len(members)
        self.arriving = [0.0] * len(members)
        #: The weight between a node and each other, in either direction.
        self.joined: list[dict[int, float]] = [{} for _ in members]
        self._links = links
        for (source, target), weight in links.items():
            self.leaving[source] += weight
            self.arriving[target] += weight
            if source != target:
                for one, other in ((source, target), (target, source)):
                    self.joined[one][other] = self.joined[one].get(other, 0.0) + weight

    def aggregated(self, community: list[int]) -> _Level:
        """The level whose nodes are the communities of this one."""
        number = {c: i for i, c in enumerate(dict.fromkeys(community))}
        members: list[set[int]] = [set() for _ in number]
        for node, held in enumerate(community):
            members[number[held]] |= self.members[node]
        links: dict[tuple[int, int], float] = {}
        for (source, target), weight in self._links.items():
            ends = (number[community[source]], number[community[target]])
            links[ends] = links.get(ends, 0.0) + weight
        return _Level(members, links)

    def modularity(self, community: list[int], gamma: float) -> float:
        if not self.total:
            return 0.0
        inside = sum(w for (s, t), w in self._links.items() if community[s] == community[t])
        leaving: dict[int, float] = {}
        arriving: dict[int, float] = {}
        for node, held in enumerate(community):
            leaving[held] = leaving.get(held, 0.0) + self.leaving[node]
            arriving[held] = arriving.get(held, 0.0) + self.arriving[node]
        expected = sum(leaving[c] * arriving[c] for c in leaving) / self.total
        return (inside - gamma * expected) / self.total


class _Moves:
    """The communities of a level while its nodes move between them."""

    def __init__(self, level: _Level, community: list[int], gamma: float) -> None:
        self.level = level
        self.community = community
        self._resolution = gamma / level.total if level.total else 0.0
        size = len(community)
        self.held = Counter(community)
        self.leaving = [0.0] * size
        self.arriving = [0.0] * size
        for node, held in enumerate(community):
            self.leaving[held] += level.leaving[node]
            self.arriving[held] += level.arriving[node]

    def lift(self, node: int) -> None:
        """Take ``node`` out of its community."""
        held = self.community[node]
        self.held[held] -= 1
        self.leaving[held] -= self.level.leaving[node]
        self.arriving[held] -= self.level.arriving[node]

    def put(self, node: int, community: int) -> None:
        self.community[node] = community
        self.held[community] += 1
        self.leaving[community] += self.level.leaving[node]
        self.arriving[community] += self.level.arriving[node]

    def expected(self, node: int, community: int) -> float:
        """The weight there would be between a lifted ``node`` and ``community`` by chance."""
        return self._resolution * (
            self.level.leaving[node] * self.arriving[community]
            + self.level.arriving[node] * self.leaving[community]
        )

    def weights(self, node: int) -> dict[int, float]:
        """The weight between ``node`` and each community it has a relationship with."""
        out: dict[int, float] = {}
        for other, weight in self.level.joined[node].items():
            held = self.community[other]
            out[held] = out.get(held, 0.0) + weight
        return out

    def pass_over(self) -> float:
        """Each node moved once to where it raises modularity most: a neighbour's community, one of
        its own, or where it is. Answers the modularity won."""
        won = 0.0
        free = [c for c in range(len(self.community)) if not self.held[c]]
        for node in range(len(self.community)):
            own = self.community[node]
            weights = self.weights(node)
            self.lift(node)
            stays = weights.pop(own, 0.0) - self.expected(node, own)
            best, gain = own, stays
            for community, weight in weights.items():
                offered = weight - self.expected(node, community)
                if offered > gain + 1e-12:  # not by the rounding of a sum
                    best, gain = community, offered
            if gain < -1e-12:  # it is not alone where it is, so some community has no node
                best, gain = free.pop(), 0.0
            self.put(node, best)
            if not self.held[own]:
                free.append(own)
            won += gain - stays
        return won / self.level.total if self.level.total else 0.0


def _moved(
    level: _Level, community: list[int], gamma: float, tolerance: float, max_iterations: int | None
) -> list[int]:
    """The communities after each node has moved, again and again until a pass wins no more than
    ``tolerance`` or ``max_iterations`` passes are done."""
    moves = _Moves(level, list(community), gamma)
    passes = 0
    while max_iterations is None or passes < max_iterations:
        passes += 1
        if moves.pass_over() <= tolerance:
            break
    return moves.community


def _first_level(graph: nx.MultiDiGraph) -> _Level:
    number = {node: i for i, node in enumerate(graph)}
    links = Counter((number[s], number[t]) for s, t in graph.edges())
    return _Level([{node} for node in graph], {ends: float(n) for ends, n in links.items()})


def louvain(
    graph: nx.MultiDiGraph, max_levels: int, max_iterations: int, tolerance: float
) -> Communities:
    """Each node moved to a neighbour's community while modularity rises, then the same over the
    graph of the communities, until no two of them join. A graph none of whose nodes join answers
    one level, each node a community."""
    level = _first_level(graph)
    levels: list[list[set[int]]] = []
    modularities: list[float] = []
    converged = False
    while len(levels) < max_levels and not converged:
        community = _moved(level, list(range(len(level.members))), 1.0, tolerance, max_iterations)
        converged = len(set(community)) == len(level.members)
        if converged and levels:
            break
        modularities.append(level.modularity(community, 1.0))
        level = level.aggregated(community)
        levels.append(level.members)
    return Communities(levels, modularities, converged)


def _refined(
    level: _Level, community: list[int], gamma: float, theta: float, rng: random.Random
) -> list[int]:
    """Each community broken into parts that are well connected: every node starts alone and joins
    a part of its own community, drawn at random, the more likely the more it raises modularity."""
    parts = _Moves(level, list(range(len(community))), gamma)
    whole = _Moves(level, list(community), gamma)
    #: The weight between each part and the rest of its community.
    outward = [
        sum(w for other, w in level.joined[node].items() if community[other] == community[node])
        for node in range(len(community))
    ]
    alone = [True] * len(community)

    def well_connected(part: int, held: int) -> bool:
        resolution = gamma / level.total
        return outward[part] >= resolution * (
            parts.leaving[part] * (whole.arriving[held] - parts.arriving[part])
            + parts.arriving[part] * (whole.leaving[held] - parts.leaving[part])
        )

    if not level.total:
        return parts.community
    for node in rng.sample(range(len(community)), len(community)):
        held = community[node]
        if not alone[node] or not well_connected(node, held):
            continue
        weights = {
            part: weight
            for part, weight in parts.weights(node).items()
            if community[part] == held  # a part is numbered by a node of it
        }
        parts.lift(node)
        choices, gains = [node], [0.0]
        for part, weight in weights.items():
            gain = weight - parts.expected(node, part)
            if gain >= 0 and well_connected(part, held):
                choices.append(part)
                gains.append(gain)
        if theta:
            most = max(gains)
            chosen = rng.choices(choices, [math.exp((g - most) / theta) for g in gains])[0]
        else:
            chosen = choices[gains.index(max(gains))]
        parts.put(node, chosen)
        if chosen != node:
            alone[chosen] = False
            outward[chosen] += outward[node] - 2 * weights[chosen]
    return parts.community


def leiden(
    graph: nx.MultiDiGraph,
    max_levels: int,
    gamma: float,
    theta: float,
    tolerance: float,
    random_seed: int,
) -> Communities:
    """Louvain, with the graph of the next level made of the well-connected parts of each
    community, so a part joined to the rest only through nodes that left can leave too. It has
    converged when a level raises modularity by no more than ``tolerance``."""
    rng = random.Random(random_seed)
    level = _first_level(graph)
    community = list(range(len(level.members)))
    levels: list[list[set[int]]] = []
    modularities: list[float] = []
    while len(levels) < max_levels:
        community = _moved(level, community, gamma, 0.0, None)
        modularity = level.modularity(community, gamma)
        if modularities and modularity - modularities[-1] <= tolerance:
            return Communities(levels, modularities, True)
        modularities.append(modularity)
        levels.append(level.aggregated(community).members)
        refined = _refined(level, community, gamma, theta, rng)
        # The next level's nodes are the parts, each starting in the community it is a part of.
        part_of = {part: community[node] for node, part in enumerate(refined)}
        level = level.aggregated(refined)
        number = {held: i for i, held in enumerate(dict.fromkeys(part_of.values()))}
        community = [number[held] for held in part_of.values()]
    return Communities(levels, modularities, False)


def label_propagation(graph: nx.MultiDiGraph, max_iterations: int) -> Propagated:
    """Each node takes the label most of its relationships lead to, the lowest of those that tie,
    until none changes. A label is the position in the projection of the node it began as."""
    targets = {node: Counter(v for _, v in graph.out_edges(node)) for node in graph}
    labels = {node: i for i, node in enumerate(graph)}
    for iteration in range(1, max_iterations + 1):
        changed = False
        for node, led_to in targets.items():
            votes: Counter[int] = Counter()
            for other, count in led_to.items():
                votes[labels[other]] += count
            if votes:
                label = min(votes, key=lambda held: (-votes[held], held))
                changed = changed or label != labels[node]
                labels[node] = label
        if not changed:
            return Propagated(labels, iteration, True)
    return Propagated(labels, max_iterations, False)
