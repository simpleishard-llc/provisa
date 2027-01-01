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
and label propagation are in :mod:`.communities`.

A relationship counts each time it is projected: two between the same nodes are two votes, two
shortest paths, two of a node's degree. A projected relationship carries its type alone, no weight.
Where scipy answers as Neo4j does (the distances, the components), it does the work; the rest is
computed here, over the arrays the projection is held as (:class:`.arrays.View`).
"""

# Requirements: REQ-2448

from __future__ import annotations

import heapq
import math
from collections.abc import Collection, Iterator, Sequence
from dataclasses import dataclass
from itertools import permutations

import numpy as np
from scipy.sparse import csgraph

from provisa.api.errors import ApiError
from provisa.graph_analytics.arrays import View
from provisa.graph_analytics.catalog import Projection


@dataclass(frozen=True)
class Ranked:
    """Each node's score, and the run that reached them: one that does not converge within its
    ``maxIterations`` answers the scores it has."""

    scores: dict[int, float]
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


def _scores(nodes: list[int], values: np.ndarray) -> dict[int, float]:
    return dict(zip(nodes, values.tolist()))


def _rank(
    graph: View, damping: float, max_iterations: int, tolerance: float, article: bool
) -> Ranked:
    """Every node starts with ``1 - d`` and sends it. A node adds ``d`` times what it is sent to
    its score, and sends that change on when it is above ``tolerance``. A change is shared over
    the node's relationships or, for ArticleRank, over their number and the average number."""
    nodes = list(graph)
    if not nodes:
        return Ranked({}, 0, True)
    a = graph.matrix
    shared = a.sum(axis=1)
    if article:
        shared = shared + shared.mean()
    share = np.divide(1.0, shared, out=np.zeros_like(shared), where=shared != 0)
    scores = np.full(len(nodes), 1 - damping)
    sent = scores
    # The first iteration is the one every node's first score is sent in.
    for iteration in range(1, max_iterations):
        change = damping * ((sent * share) @ a)
        scores = scores + change
        sent = np.where(change > tolerance, change, 0.0)
        if not sent.any():
            return Ranked(_scores(nodes, scores), iteration, True)
    return Ranked(_scores(nodes, scores), max_iterations, False)


def page_rank(graph: View, damping_factor: float, max_iterations: int, tolerance: float) -> Ranked:
    """Neo4j's PageRank: ``(1 - d) + d * sum(score / out-degree)`` over the nodes with a
    relationship to the node. A node with no outgoing relationship passes its score to none."""
    return _rank(graph, damping_factor, max_iterations, tolerance, article=False)


def article_rank(
    graph: View, damping_factor: float, max_iterations: int, tolerance: float
) -> Ranked:
    """PageRank with each score shared over the node's out-degree and the average out-degree, so
    a node with few relationships passes less of its score to each."""
    return _rank(graph, damping_factor, max_iterations, tolerance, article=True)


def eigenvector(graph: View, max_iterations: int, tolerance: float) -> Ranked:
    """The power iteration, scores of length 1 after each step. As in Neo4j a step adds what a
    node is sent to the score it has, and what is sent is the score before it was brought to
    length 1: ``held`` is the score's share beside it, which falls as the scores grow."""
    nodes = list(graph)
    if not nodes:
        return Ranked({}, 0, True)
    a = graph.matrix
    scores = np.full(len(nodes), len(nodes) ** -0.5)
    held = len(nodes) ** 0.5
    for iteration in range(1, max_iterations):
        last = scores
        scores = held * last + last @ a
        length = float(np.linalg.norm(scores))
        scores = scores / length
        held /= length
        if np.absolute(scores - last).max() <= tolerance:
            return Ranked(_scores(nodes, scores), iteration, True)
    return Ranked(_scores(nodes, scores), max_iterations, False)


def degree(graph: View, orientation: str) -> dict[int, float]:
    """Each node's relationships: the outgoing (``NATURAL``), the incoming (``REVERSE``) or both."""
    out, into = graph.matrix.sum(axis=1), graph.matrix.sum(axis=0)
    counted = {"NATURAL": out, "REVERSE": into, "UNDIRECTED": out + into}[orientation]
    return _scores(graph.nodes, counted)


#: The most nodes and relationships one call of scipy's search visits, over all of its rows. It holds
#: the interpreter until it returns, so that no other thread of the worker runs: a quarter of a
#: second at this many. 128 rows of 3,000,000 relationships held it for 10 s, and uvicorn's
#: supervisor kills a worker that does not answer (docker-compose.app.yml).
_VISITED_AT_ONCE = 10_000_000


def _distances(graph: View, nodes: list[int]) -> Iterator[np.ndarray]:
    """The relationships on the shortest path from each node (a row) to each (a column), infinite
    where there is none; some rows at a time, all of them being too many to hold."""
    if not nodes:
        return
    a = graph.matrix
    at_once = min(128, max(1, _VISITED_AT_ONCE // (len(nodes) + a.nnz)))
    for first in range(0, len(nodes), at_once):
        rows = np.arange(first, min(first + at_once, len(nodes)))
        yield csgraph.dijkstra(a, unweighted=True, indices=rows)


def closeness(graph: View, wasserman_faust: bool) -> dict[int, float]:
    """The nodes that reach a node over the sum of their distances to it; with
    ``wasserman_faust``, times the share of the graph's other nodes that they are."""
    nodes = list(graph)
    others = np.zeros(len(nodes))
    farness = np.zeros(len(nodes))
    for distance in _distances(graph, nodes):
        reached = np.isfinite(distance) & (distance > 0)
        others += reached.sum(axis=0)
        farness += np.where(reached, distance, 0.0).sum(axis=0)
    scores = np.divide(others, farness, out=np.zeros(len(nodes)), where=farness > 0)
    if wasserman_faust and len(nodes) > 1:
        scores = scores * others / (len(nodes) - 1)
    return _scores(nodes, scores)


def harmonic(graph: View) -> dict[int, float]:
    """The sum of ``1 / distance`` from each node that reaches a node, over the number of the
    graph's other nodes."""
    nodes = list(graph)
    near = np.zeros(len(nodes))
    for distance in _distances(graph, nodes):
        near += np.divide(1.0, distance, out=np.zeros_like(distance), where=distance > 0).sum(
            axis=0
        )
    return _scores(nodes, near / max(len(nodes) - 1, 1))


def _sampled(graph: View, size: int, seed: int | None) -> list[int]:
    """The positions of ``size`` nodes drawn at random, a node's chance in proportion to its
    out-degree."""
    nodes = range(len(graph))
    if size >= len(nodes):
        return list(nodes)
    degrees = graph.matrix.sum(axis=1)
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


def weakly_connected_components(graph: View, consecutive_ids: bool) -> dict[int, int]:
    """Each node's component, its relationships read in either direction."""
    return _components(graph, "weak", consecutive_ids)


def strongly_connected_components(graph: View, consecutive_ids: bool) -> dict[int, int]:
    """Each node's component: the nodes it reaches that reach it."""
    return _components(graph, "strong", consecutive_ids)


def _components(graph: View, connection: str, consecutive_ids: bool) -> dict[int, int]:
    """Each node's component, known as :func:`numbered` knows a group."""
    if not len(graph):
        return {}
    _count, component = csgraph.connected_components(graph.matrix, connection=connection)
    _each, first, of = np.unique(component, return_index=True, return_inverse=True)
    if consecutive_ids:
        first = np.argsort(np.argsort(first))
    return dict(zip(graph, first[of].tolist()))


def _shows(graph: View, triangle: tuple[int, ...], label_filter: Sequence[str]) -> bool:
    """Whether each label of ``label_filter`` is carried by a node of ``triangle`` of its own."""
    return any(
        all(label in graph.labels[n] for label, n in zip(label_filter, some))
        for some in permutations(triangle, len(label_filter))
    )


def triangle_count(
    graph: View, max_degree: int | None = None, label_filter: Sequence[str] = ()
) -> dict[int, int]:
    """The triangles each node is in. A node of a degree above ``max_degree`` is left out, as are
    its triangles, and answers -1."""
    degrees = graph.degrees()
    counts = [-1 if max_degree is not None and d > max_degree else 0 for d in degrees]
    # Each node's neighbours further on in the projection: a triangle is met once, at its first.
    later: list[set[int]] = [set() for _ in counts]
    for node, led_to in enumerate(graph.counted()):
        for other in led_to:
            if node != other and counts[node] != -1 and counts[other] != -1:
                later[min(node, other)].add(max(node, other))
    for first, after in enumerate(later):
        for second in after:
            for third in after & later[second]:
                if _shows(graph, (first, second, third), label_filter):
                    for node in (first, second, third):
                        counts[node] += 1
    return dict(zip(graph, counts))


def local_clustering_coefficient(graph: View, triangles: dict[int, int]) -> dict[int, float]:
    """The share of the pairs of a node's neighbours that are neighbours: each neighbour is one,
    however many relationships lead to it."""
    out: dict[int, float] = {}
    led_to = graph.led_to()
    for node, count in triangles.items():
        neighbours = len(set(led_to[node]) - {node})
        out[node] = 2 * count / (neighbours * (neighbours - 1)) if neighbours > 1 else 0.0
    return out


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


def _percentile(ordered: list[float], percent: float) -> float:
    """The smallest value at or above ``percent`` of ``ordered`` (nearest rank)."""
    rank = max(1, math.ceil(percent / 100 * len(ordered)))
    return ordered[rank - 1]


def distribution(values: list[float], percents: tuple[float, ...]) -> dict[str, float]:
    """min, max, mean and each percentile of ``values``, keyed as Neo4j keys them (``p50``,
    ``p999`` for 99.9); empty when there are none."""
    if not values:
        return {}
    ordered = sorted(values)
    out: dict[str, float] = {
        "min": ordered[0],
        "max": ordered[-1],
        "mean": sum(ordered) / len(ordered),
    }
    for percent in percents:
        key = "p" + (
            str(int(percent)) if percent == int(percent) else str(percent).replace(".", "")
        )
        out[key] = _percentile(ordered, percent)
    return out


#: The percentiles Neo4j answers in a centrality distribution and in a component distribution.
CENTRALITY_PERCENTILES = (50.0, 75.0, 90.0, 95.0, 99.0, 99.9)
COMPONENT_PERCENTILES = (1.0, 5.0, 10.0, 25.0, 50.0, 75.0, 90.0, 95.0, 99.0, 99.9)
#: The percentiles Neo4j answers in a similarity distribution, beside its standard deviation.
SIMILARITY_PERCENTILES = (1.0, 5.0, 10.0, 25.0, 50.0, 75.0, 90.0, 95.0, 99.0, 100.0)
