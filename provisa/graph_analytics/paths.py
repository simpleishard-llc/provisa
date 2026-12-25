# Copyright (c) 2026 Kenneth Stott
# Canary: 58bf474c-a496-4b4c-a92f-597676b55f08
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Walks and shortest paths over a projection (REQ-2448): breadth-first and depth-first search,
the shortest path to a node, the distance between every two and the spanning tree, in the order the
Graph Data Science library visits nodes.

A projection holds no relationship weight, so each relationship costs 1. A node's neighbours are
visited in the projection's order, as Neo4j visits them, never the order its relationships were
read in: an answer is the same on every worker.
"""

# Requirements: REQ-2448

from __future__ import annotations

from collections import deque
from collections.abc import Collection, Iterator

import networkx as nx

type Neighbours = dict[int, list[int]]


def neighbours(graph: nx.MultiDiGraph) -> Neighbours:
    """The nodes each node leads to, in the projection's order, each once."""
    at = {node: i for i, node in enumerate(graph)}
    return {node: sorted(graph.successors(node), key=at.__getitem__) for node in graph}


def breadth_first(
    leads: Neighbours, source: int, targets: Collection[int], max_depth: int
) -> list[int]:
    """The nodes in the order they are visited, to the first of ``targets`` reached; ``max_depth``
    -1 is no bound."""
    visited = {source}
    queue = deque([(source, 0)])
    order: list[int] = []
    while queue:
        node, depth = queue.popleft()
        order.append(node)
        if node in targets:
            break
        if depth == max_depth:
            continue
        for target in leads[node]:
            if target not in visited:
                visited.add(target)
                queue.append((target, depth + 1))
    return order


def depth_first(
    leads: Neighbours, source: int, targets: Collection[int], max_depth: int
) -> list[int]:
    """As :func:`breadth_first`, each time from the node seen last: of a node's neighbours, the
    last in the projection's order is visited first, as Neo4j visits it."""
    visited = {source}
    stack = [(source, 0)]
    order: list[int] = []
    while stack:
        node, depth = stack.pop()
        order.append(node)
        if node in targets:
            break
        if depth == max_depth:
            continue
        for target in leads[node]:
            if target not in visited:
                visited.add(target)
                stack.append((target, depth + 1))
    return order


def shortest(leads: Neighbours, source: int, targets: Collection[int]) -> Iterator[list[int]]:
    """The shortest path to each of ``targets`` that ``source`` reaches, the nearest first."""
    wanted = set(targets)
    came_from = {source: source}
    queue = deque([source])
    while queue and wanted:
        node = queue.popleft()
        if node in wanted:
            wanted.discard(node)
            path = [node]
            while path[-1] != source:
                path.append(came_from[path[-1]])
            yield path[::-1]
        for target in leads[node]:
            if target not in came_from:
                came_from[target] = node
                queue.append(target)


def distances(leads: Neighbours) -> Iterator[tuple[int, int, int]]:
    """The distance from every node to each other node it reaches."""
    for source in leads:
        found = {source: 0}
        queue = deque([source])
        while queue:
            node = queue.popleft()
            if node != source:
                yield source, node, found[node]
            for target in leads[node]:
                if target not in found:
                    found[target] = found[node] + 1
                    queue.append(target)


def spanning_tree(leads: Neighbours, source: int) -> dict[int, int]:
    """Each node ``source`` reaches to its parent in a spanning tree, ``source`` to itself. Every
    relationship costs the same, so every spanning tree is a least and a greatest one."""
    parents = {source: source}
    queue = deque([source])
    while queue:
        node = queue.popleft()
        for target in leads[node]:
            if target not in parents:
                parents[target] = node
                queue.append(target)
    return parents
