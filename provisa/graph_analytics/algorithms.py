# Copyright (c) 2026 Kenneth Stott
# Canary: 7e157081-759d-4d9d-a087-464268d51553
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The algorithms over a projection (REQ-2448), each answering what networkx answers.

PageRank is networkx's power iteration (``networkx.pagerank``) run here so that a run that has
not converged within ``maxIterations`` answers its scores with ``didConverge`` false and the
iterations it ran, as Neo4j answers it, where networkx raises. Its scores are networkx's: they sum
to one over the graph.
"""

# Requirements: REQ-2448

from __future__ import annotations

import math
from dataclasses import dataclass

import networkx as nx
import numpy as np
import scipy.sparse

from provisa.api.errors import ApiError
from provisa.graph_analytics.catalog import Projection


@dataclass(frozen=True)
class PageRank:
    scores: dict[str, float]
    ran_iterations: int
    did_converge: bool


def subgraph(
    projection: Projection, procedure: str, node_labels: list[str], relationship_types: list[str]
) -> nx.MultiDiGraph:
    """The projection's nodes carrying one of ``node_labels`` and its relationships of one of
    ``relationship_types`` between them (``*``: every one); a label or type it does not hold is
    refused by name, as Neo4j refuses it."""
    graph = projection.graph
    held_labels = {label for _, labels in graph.nodes(data="labels") for label in labels}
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
    every_label = "*" in node_labels
    every_type = "*" in relationship_types
    nodes = [
        n
        for n, labels in graph.nodes(data="labels")
        if every_label or set(labels) & set(node_labels)
    ]
    out = nx.MultiDiGraph()
    out.add_nodes_from((n, graph.nodes[n]) for n in nodes)
    out.add_edges_from(
        (u, v, d)
        for u, v, d in graph.edges(data=True)
        if u in out and v in out and (every_type or d["type"] in relationship_types)
    )
    return out


def page_rank(
    graph: nx.MultiDiGraph, damping_factor: float, max_iterations: int, tolerance: float
) -> PageRank:
    """networkx's PageRank power iteration (``networkx.pagerank``, unweighted: each relationship
    counts once), stopped after ``max_iterations`` whether or not it converged."""
    nodes = list(graph)
    n = len(nodes)
    if n == 0:
        return PageRank({}, 0, True)
    # A projection's relationships carry no weight: each counts as one, parallel ones summed.
    a = nx.to_scipy_sparse_array(graph, nodelist=nodes, weight="weight", dtype=float)
    out_weight = a.sum(axis=1)
    inverse = np.zeros_like(out_weight)
    inverse[out_weight != 0] = 1.0 / out_weight[out_weight != 0]
    a = scipy.sparse.csr_array(scipy.sparse.diags_array(inverse) @ a)
    x = np.repeat(1.0 / n, n)
    p = np.repeat(1.0 / n, n)
    dangling = np.where(out_weight == 0)[0]
    for iteration in range(1, max_iterations + 1):
        last = x
        x = damping_factor * (x @ a + sum(x[dangling]) * p) + (1 - damping_factor) * p
        if np.absolute(x - last).sum() < n * tolerance:
            return PageRank(dict(zip(nodes, map(float, x))), iteration, True)
    return PageRank(dict(zip(nodes, map(float, x))), max_iterations, False)


def weakly_connected_components(graph: nx.MultiDiGraph, consecutive_ids: bool) -> dict[str, int]:
    """Each node's component, its relationships read in either direction. A component is known
    by the position in the projection of its first node, or, with ``consecutive_ids``, by its
    rank among the components in that order (0, 1, 2, ...)."""
    position = {node: i for i, node in enumerate(graph)}
    components = sorted(
        (min(position[n] for n in component), component)
        for component in nx.weakly_connected_components(graph)
    )
    out: dict[str, int] = {}
    for rank, (first, component) in enumerate(components):
        for node in component:
            out[node] = rank if consecutive_ids else first
    return out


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
