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
Graph Data Science library visits nodes. They run in Rust (rust/ops/graph), which knows a node by
its position in the graph; here each is known by its id.

A projection holds no relationship weight, so each relationship costs 1. A node's neighbours are
visited in the projection's order, as Neo4j visits them, never the order its relationships were
read in: an answer is the same on every worker.
"""

# Requirements: REQ-2448

from __future__ import annotations

from collections.abc import Collection
from typing import NamedTuple

import numpy as np

from provisa.graph_analytics.algorithms import LARGEST
from provisa.graph_analytics.arrays import View


class Pairs(NamedTuple):
    """Two nodes and the distance from the first to the second, a place in each for each pair."""

    sources: np.ndarray
    targets: np.ndarray
    distances: np.ndarray


class Tree(NamedTuple):
    """The nodes a spanning tree holds, in the projection's order, and the parent of each."""

    nodes: np.ndarray
    parents: np.ndarray


def _at(graph: View, node: int) -> int:
    position = graph.position(node)
    assert position is not None, "a search is from and to nodes of its graph"
    return position


def _nodes(graph: View, positions: bytearray) -> np.ndarray:
    return graph.ids[np.frombuffer(positions, dtype=np.uint32)]


def _visited(
    graph: View, source: int, targets: Collection[int], max_depth: int, depth_first: bool
) -> list[int]:
    most = None if max_depth == -1 else min(max_depth, LARGEST)
    ends = [_at(graph, target) for target in targets]
    found = graph.compiled.visited(_at(graph, source), ends, most, depth_first)
    return _nodes(graph, found).tolist()


def breadth_first(graph: View, source: int, targets: Collection[int], max_depth: int) -> list[int]:
    """The nodes in the order they are visited, to the first of ``targets`` reached; ``max_depth``
    -1 is no bound."""
    return _visited(graph, source, targets, max_depth, False)


def depth_first(graph: View, source: int, targets: Collection[int], max_depth: int) -> list[int]:
    """As :func:`breadth_first`, each time from the node seen last: of a node's neighbours, the
    last in the projection's order is visited first, as Neo4j visits it."""
    return _visited(graph, source, targets, max_depth, True)


def shortest(graph: View, source: int, targets: Collection[int]) -> list[list[int]]:
    """The shortest path to each of ``targets`` that ``source`` reaches, the nearest first."""
    ends, nodes = graph.compiled.shortest(
        _at(graph, source), [_at(graph, target) for target in targets]
    )
    last = np.frombuffer(ends, dtype=np.int64).tolist()
    passed = _nodes(graph, nodes).tolist()
    return [passed[first:end] for first, end in zip([0, *last], last)]


def distances(graph: View, most: int) -> Pairs | None:
    """The distance from every node to each other node it reaches, by source and the nearest
    first; None where they are more than ``most``."""
    found = graph.compiled.distances(most)
    if found is None:
        return None
    sources, targets, far = found
    return Pairs(
        _nodes(graph, sources),
        _nodes(graph, targets),
        np.frombuffer(far, dtype=np.uint32).astype(np.float64),
    )


def spanning_tree(graph: View, source: int) -> Tree:
    """A spanning tree of the nodes ``source`` reaches, ``source`` its own parent. Every
    relationship costs the same, so every spanning tree is a least and a greatest one."""
    parents = np.frombuffer(graph.compiled.spanning_tree(_at(graph, source)), dtype=np.int64)
    reached = np.flatnonzero(parents >= 0)
    return Tree(graph.ids[reached], graph.ids[parents[reached]])
