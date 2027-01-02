# Copyright (c) 2026 Kenneth Stott
# Canary: 7e157081-759d-4d9d-a087-464268d51553
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The algorithms over a projection (REQ-2448), each answering what Neo4j answers. Louvain, Leiden
and label propagation are in :mod:`.communities`, the searches and paths in :mod:`.paths`.

A relationship counts each time it is projected: two between the same nodes are two votes, two
shortest paths, two of a node's degree. A projected relationship carries its type alone, no weight.
All but betweenness and k-core run in Rust (rust/ops/graph), over the arrays the projection is held
as, without the interpreter and on at most four cores a call; each answers an array, a value for
each node of the :class:`.arrays.View` in its order.
"""

# Requirements: REQ-2448

from __future__ import annotations

import heapq
import math
from collections.abc import Collection, Sequence
from dataclasses import dataclass

import numpy as np

from provisa.api.errors import ApiError
from provisa.graph_analytics.arrays import View
from provisa.graph_analytics.catalog import Projection


@dataclass(frozen=True)
class Ranked:
    """Each node's score, and the run that reached them: one that does not converge within its
    ``maxIterations`` answers the scores it has."""

    scores: np.ndarray
    ran_iterations: int
    did_converge: bool


def subgraph(
    projection: Projection, procedure: str, node_labels: list[str], relationship_types: list[str]
) -> View:
    """The projection's nodes carrying one of ``node_labels`` and its relationships of one of
    ``relationship_types`` between them (``*``: every one); a label or type it does not hold is
    refused by name, as Neo4j refuses it."""
    graph = projection.graph
    held_labels = set(graph.labels())
    held_types = set(projection.orientations)
    for asked, held, what in (
        (node_labels, held_labels, "nodeLabels"),
        (relationship_types, held_types, "relationshipTypes"),
    ):
        missing = [x for x in asked if x != "*" and x not in held]
        if missing:
            raise ApiError(
                400,
                "gds.filter_not_projected",
                f"{procedure}: Could not find the specified `{what}` of "
                f"{', '.join(repr(m) for m in missing)}. Available are "
                f"{', '.join(repr(h) for h in sorted(held))}.",
                procedure=procedure,
                filter=what,
                missing=missing,
            )
    return View(
        graph.view(
            None if "*" in node_labels else node_labels,
            None if "*" in relationship_types else relationship_types,
        )
    )


# --- centrality ----------------------------------------------------------------------------------


#: The largest number the algorithms in Rust take: a bound above it bounds nothing.
LARGEST = 2**63 - 1


def _floats(values: bytearray) -> np.ndarray:
    return np.frombuffer(values, dtype=np.float64)


def _wholes(values: bytearray) -> np.ndarray:
    return np.frombuffer(values, dtype=np.int64)


def _ranked(found: tuple[bytearray, int, bool]) -> Ranked:
    scores, ran_iterations, did_converge = found
    return Ranked(_floats(scores), ran_iterations, did_converge)


def page_rank(graph: View, damping_factor: float, max_iterations: int, tolerance: float) -> Ranked:
    """Neo4j's PageRank: ``(1 - d) + d * sum(score / out-degree)`` over the nodes with a
    relationship to the node. A node with no outgoing relationship passes its score to none."""
    most = min(max_iterations, LARGEST)
    return _ranked(graph.compiled.page_rank(damping_factor, most, tolerance, False))


def article_rank(
    graph: View, damping_factor: float, max_iterations: int, tolerance: float
) -> Ranked:
    """PageRank with each score shared over the node's out-degree and the average out-degree, so
    a node with few relationships passes less of its score to each."""
    most = min(max_iterations, LARGEST)
    return _ranked(graph.compiled.page_rank(damping_factor, most, tolerance, True))


def eigenvector(graph: View, max_iterations: int, tolerance: float) -> Ranked:
    """The power iteration, as Neo4j runs it."""
    return _ranked(graph.compiled.eigenvector(min(max_iterations, LARGEST), tolerance))


def closeness(graph: View, wasserman_faust: bool) -> np.ndarray:
    """The nodes that reach a node over the sum of their distances to it; with
    ``wasserman_faust``, times the share of the graph's other nodes that they are."""
    return _floats(graph.compiled.closeness(wasserman_faust))


def harmonic(graph: View) -> np.ndarray:
    """The sum of ``1 / distance`` from each node that reaches a node, over the number of the
    graph's other nodes."""
    return _floats(graph.compiled.harmonic())


def _sampled(graph: View, size: int, seed: int | None) -> list[int]:
    """The positions of ``size`` nodes drawn at random, a node's chance in proportion to its
    out-degree."""
    nodes = range(len(graph))
    if size >= len(nodes):
        return list(nodes)
    degrees = graph.degrees()
    # Exponential waiting times of these rates: the first ``size`` to arrive are such a draw.
    waits = np.random.default_rng(seed).exponential(size=len(nodes))
    arrives = np.divide(waits, degrees, out=np.full(len(nodes), np.inf), where=degrees > 0)
    return np.argsort(arrives, kind="stable")[:size].tolist()


def betweenness(
    graph: View, undirected: bool, sampling_size: int | None, sampling_seed: int | None
) -> dict[int, float]:
    """Brandes' algorithm: over the shortest paths between each two nodes, the share that pass
    through a node. An undirected projection holds each relationship both ways, so each path is
    met twice and counted once. ``sampling_size`` takes the paths from that many nodes alone."""
    targets = graph.counted()
    scores = [0.0] * len(graph)
    size = len(graph) if sampling_size is None else sampling_size
    sources = _sampled(graph, size, sampling_seed)
    for source in sources:
        distance = {source: 0}
        paths: dict[int, int] = {source: 1}
        before: dict[int, list[tuple[int, int]]] = {source: []}
        met = [source]
        for node in met:  # grows as it is read: the nodes in order of distance
            for target, count in targets[node].items():
                if target not in distance:
                    distance[target] = distance[node] + 1
                    paths[target] = 0
                    before[target] = []
                    met.append(target)
                if distance[target] == distance[node] + 1:
                    paths[target] += paths[node] * count
                    before[target].append((node, count))
        depends = dict.fromkeys(met, 0.0)
        for node in reversed(met):
            for last, count in before[node]:
                depends[last] += paths[last] * count / paths[node] * (1 + depends[node])
            if node != source:
                scores[node] += depends[node]
    if undirected:
        scores = [score / 2 for score in scores]
    return dict(zip(graph, scores))


# --- components, triangles and cores ---------------------------------------------------------------


def numbered(
    graph: View, groups: Collection[Collection[int]], consecutive_ids: bool
) -> dict[int, int]:
    """Each node's group. A group is known by the position in the projection of its first node,
    or, with ``consecutive_ids``, by its rank among the groups in that order (0, 1, 2, ...)."""
    position = {node: i for i, node in enumerate(graph)}
    ordered = sorted((min(position[n] for n in group), group) for group in map(tuple, groups))
    held = {
        node: rank if consecutive_ids else first
        for rank, (first, group) in enumerate(ordered)
        for node in group
    }
    return {node: held[node] for node in graph}


def weakly_connected_components(graph: View, consecutive_ids: bool) -> np.ndarray:
    """Each node's component, its relationships read in either direction, known as
    :func:`numbered` knows a group."""
    return _wholes(graph.compiled.components(False, consecutive_ids))


def strongly_connected_components(graph: View, consecutive_ids: bool) -> np.ndarray:
    """Each node's component: the nodes it reaches that reach it, known as :func:`numbered` knows
    a group."""
    return _wholes(graph.compiled.components(True, consecutive_ids))


def triangle_count(
    graph: View, max_degree: int | None = None, label_filter: Sequence[str] = ()
) -> np.ndarray:
    """The triangles each node of an undirected graph is in; with ``label_filter`` (up to three),
    those in which each label is carried by a node of its own. A node of a degree above
    ``max_degree`` is left out, as are its triangles, and answers -1."""
    most = LARGEST if max_degree is None else min(max_degree, LARGEST)
    return _wholes(graph.compiled.triangles(most, [*label_filter]))


def local_clustering_coefficient(graph: View, triangles: np.ndarray) -> np.ndarray:
    """The share of the pairs of a node's neighbours that are neighbours, of the ``triangles`` it
    is in: each neighbour is one, however many relationships lead to it."""
    return _floats(graph.compiled.clustering(triangles))


def k_core(graph: View) -> dict[int, int]:
    """Each node's core value: the largest ``k`` for which it is in a part of the graph where every
    node has ``k`` relationships. The node with the fewest left is taken out, again and again."""
    links = graph.counted()
    for node, led_to in enumerate(links):
        led_to.pop(node, None)
    left = [sum(led_to.values()) for led_to in links]
    waiting = [(count, node) for node, count in enumerate(left)]
    heapq.heapify(waiting)
    core = 0
    out: dict[int, int] = {}
    while waiting:
        count, node = heapq.heappop(waiting)
        if node in out or count != left[node]:
            continue  # counted again since it was put here
        core = max(core, count)
        out[node] = core
        for other, joined in links[node].items():
            if other not in out:
                left[other] -= joined
                heapq.heappush(waiting, (left[other], other))
    return {n: out[i] for i, n in enumerate(graph)}


# --- distributions ---------------------------------------------------------------------------------


def distribution(
    values: np.ndarray | Sequence[float], percents: tuple[float, ...]
) -> dict[str, float]:
    """min, max, mean and each percentile of ``values`` (the smallest value at or above it, by
    nearest rank), keyed as Neo4j keys them (``p50``, ``p999`` for 99.9); empty when there are
    none."""
    ordered = np.sort(np.asarray(values, dtype=np.float64))
    if not len(ordered):
        return {}
    out = {
        "min": float(ordered[0]),
        "max": float(ordered[-1]),
        "mean": float(ordered.mean()),
    }
    for percent in percents:
        key = "p" + (
            str(int(percent)) if percent == int(percent) else str(percent).replace(".", "")
        )
        out[key] = float(ordered[max(1, math.ceil(percent / 100 * len(ordered))) - 1])
    return out


#: The percentiles Neo4j answers in a centrality distribution and in a component distribution.
CENTRALITY_PERCENTILES = (50.0, 75.0, 90.0, 95.0, 99.0, 99.9)
COMPONENT_PERCENTILES = (1.0, 5.0, 10.0, 25.0, 50.0, 75.0, 90.0, 95.0, 99.0, 99.9)
#: The percentiles Neo4j answers in a similarity distribution, beside its standard deviation.
SIMILARITY_PERCENTILES = (1.0, 5.0, 10.0, 25.0, 50.0, 75.0, 90.0, 95.0, 99.0, 100.0)
