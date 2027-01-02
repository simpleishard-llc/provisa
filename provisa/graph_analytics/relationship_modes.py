# Copyright (c) 2026 Kenneth Stott
# Canary: c4f689bb-a5d6-4b70-ad3a-2c0e14eef706
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The Graph Data Science algorithms that answer pairs of nodes or paths (REQ-2448), as built-in
commands under their Neo4j names, configuration keys, defaults and result columns: node
similarity, k-nearest neighbours, the shortest paths, breadth-first and depth-first search and the
spanning tree. ``stream`` answers a row for each, ``stats`` one row of the run, and ``mutate`` that
row with each added to the projection as a relationship of ``mutateRelationshipType``. Each has
the modes Neo4j gives it and is run as the algorithms of :mod:`.modes` are.

A relationship weight is refused by name, as it is everywhere a projection is read, so a path
costs 1 for each relationship.
"""

# Requirements: REQ-2448

from __future__ import annotations

import asyncio
import statistics
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any

import numpy as np

from provisa.api.errors import ApiError
from provisa.graph_analytics import algorithms, catalog, path_values, paths, similarity
from provisa.graph_analytics.arrays import MISSING, View, off_the_loop
from provisa.graph_analytics.catalog import Relationships
from provisa.graph_analytics.modes import WEIGHTED, Call, Clock, Mode, opened
from provisa.graph_analytics.path_values import Walk


@dataclass(frozen=True)
class Found:
    """What an algorithm found."""

    #: The stream's columns, each a value for each row; without the path.
    columns: dict[str, np.ndarray | Sequence[Any]]
    #: The path of each row, where the stream answers one.
    walks: list[Walk] | None = None
    #: What mutate adds: two nodes and the value of the relationship between them.
    relationships: Relationships = Relationships.of(())
    #: Columns of the stats and mutate row.
    summary: dict[str, Any] = field(default_factory=dict)

    def rows(self) -> list[dict[str, Any]]:
        held = [c.tolist() if isinstance(c, np.ndarray) else c for c in self.columns.values()]
        return [dict(zip(self.columns, row)) for row in zip(*held, strict=True)]


@dataclass(frozen=True)
class Relating:
    """One algorithm: its Neo4j name, its configuration beside the keys every one has, and how it
    is computed."""

    name: str
    config: dict[str, Any]
    compute: Callable[[Call], Found]
    #: The stats and mutate columns worked out from the answer (``postProcessingMillis``); None
    #: where Neo4j answers no such time.
    measured: Callable[[Found], dict[str, Any]] | None = lambda _found: {}
    #: The property of the relationships mutate adds: the ``mutateProperty`` the call names, one
    #: always so named, or none.
    adds: str | None = None
    names_property: bool = False
    undirected_only: bool = False
    #: Columns Neo4j answers in stats and not in mutate.
    stats_only: tuple[str, ...] = ()

    async def _run(
        self, args: dict, state: Any, mode: str, extra: dict[str, Any]
    ) -> tuple[catalog.Projection, Call, Found, Clock]:
        held, call, clock = await opened(
            f"gds.{self.name}.{mode}",
            args,
            state,
            {**self.config, **extra},
            undirected_only=self.undirected_only,
        )
        with clock.phase("computeMillis"):
            found = await off_the_loop(lambda: self.compute(call), call.graph)
        return held, call, found, clock

    async def stream(self, args: dict, state: Any, role: str) -> list[dict]:
        _held, call, found, _clock = await self._run(args, state, "stream", {})
        rows = await asyncio.to_thread(found.rows)
        if found.walks is None:
            return rows
        walked = await path_values.paths_of(state, role, call.procedure, found.walks)
        return [{**row, "path": path} for row, path in zip(rows, walked, strict=True)]

    def _summed(self, call: Call, found: Found, clock: Clock) -> dict[str, Any]:
        row = {**found.summary, "configuration": call.config}
        if self.measured is not None:
            with clock.phase("postProcessingMillis"):
                row |= self.measured(found)
        return row

    async def stats(self, args: dict, state: Any, _role: str) -> list[dict]:
        _held, call, found, clock = await self._run(args, state, "stats", {})
        row = await asyncio.to_thread(self._summed, call, found, clock)
        return [{**row, **clock.millis}]

    async def mutate(self, args: dict, state: Any, _role: str) -> list[dict]:
        extra: dict[str, Any] = {"mutateRelationshipType": None}
        if self.names_property:
            extra["mutateProperty"] = None
        held, call, found, clock = await self._run(args, state, "mutate", extra)
        row = await asyncio.to_thread(self._summed, call, found, clock)
        with clock.phase("mutateMillis"):
            row["relationshipsWritten"] = await catalog.mutate_relationships(
                state,
                call.procedure,
                held,
                str(call.config["mutateRelationshipType"]),
                str(call.config["mutateProperty"]) if self.names_property else self.adds,
                found.relationships,
            )
        row |= clock.millis
        return [{k: v for k, v in row.items() if k not in self.stats_only}]


def _missing(call: Call, key: str) -> ApiError:
    return ApiError(
        400,
        "gds.configuration_missing",
        f"{call.procedure}: No value specified for the mandatory configuration parameter `{key}`",
        procedure=call.procedure,
        key=key,
    )


def _node(call: Call, key: str, value: Any) -> int:
    """The node of the graph the call runs over that ``value``, given as ``key``, is the id of."""
    if not isinstance(value, int) or isinstance(value, bool):
        raise call.refused(key, "a node or its id")
    if call.graph.position(value) is None:
        raise ApiError(
            400,
            "gds.node_not_projected",
            f"{call.procedure}: {key} names the node with id {value}, which does not exist in the "
            "in-memory graph",
            procedure=call.procedure,
            key=key,
            id=value,
        )
    return value


def _source(call: Call) -> int:
    if call.config["sourceNode"] is None:
        raise _missing(call, "sourceNode")
    return _node(call, "sourceNode", call.config["sourceNode"])


def _targets(call: Call, key: str = "targetNodes") -> list[int]:
    given = call.config[key]
    return [_node(call, key, t) for t in (given if isinstance(given, list) else [given])]


# --- paths -------------------------------------------------------------------------------------------


def _searched(
    walk: Callable[[View, int, list[int], int], list[int]],
) -> Callable[[Call], Found]:
    def compute(call: Call) -> Found:
        source = _source(call)
        visited = walk(call.graph, source, _targets(call), call.whole("maxDepth", -1))
        return Found(
            {"sourceNode": [source], "nodeIds": [visited]},
            [Walk(visited, "NEXT")],
            Relationships.of([(a, b, None) for a, b in zip(visited, visited[1:])]),
        )

    return compute


_SEARCH = {"sourceNode": None, "targetNodes": [], "maxDepth": -1}
_BFS = Relating("bfs", _SEARCH, _searched(paths.breadth_first))
bfs_stream, bfs_stats, bfs_mutate = _BFS.stream, _BFS.stats, _BFS.mutate
_DFS = Relating("dfs", _SEARCH, _searched(paths.depth_first))
dfs_stream, dfs_mutate = _DFS.stream, _DFS.mutate


def _shortest(call: Call) -> Found:
    source = _source(call)
    key = "targetNode" if call.config["targetNode"] is not None else "targetNodes"
    if call.config[key] in (None, []):
        raise _missing(call, "targetNodes")
    found = paths.shortest(call.graph, source, _targets(call, key))
    costs = [[float(n) for n in range(len(path))] for path in found]
    return Found(
        {
            "index": range(len(found)),
            "sourceNode": [source] * len(found),
            "targetNode": [path[-1] for path in found],
            "totalCost": [cost[-1] for cost in costs],
            "nodeIds": found,
            "costs": costs,
        },
        [
            Walk(path, f"PATH_{i}", cost)
            for i, (path, cost) in enumerate(zip(found, costs, strict=True))
        ],
        Relationships.of(
            [(source, path[-1], cost[-1]) for path, cost in zip(found, costs, strict=True)]
        ),
    )


_DIJKSTRA = Relating(
    "shortestPath.dijkstra",
    # targetNode: the name targetNodes had before it took several, which Neo4j still reads.
    {**WEIGHTED, "sourceNode": None, "targetNodes": None, "targetNode": None},
    _shortest,
    adds="totalCost",
)
dijkstra_stream, dijkstra_mutate = _DIJKSTRA.stream, _DIJKSTRA.mutate


#: The most pairs of nodes one call answers the distance of: every two of 3,000 nodes, and some.
#: They are as many as the square of the nodes, 3.6 thousand million for 60,000, and are found
#: faster than the memory of a server lasts.
MOST_PAIRS = 10_000_000


def _all_pairs(call: Call) -> Found:
    # Two nodes with no path between them have no row, as Neo4j answers none.
    found = paths.distances(call.graph, MOST_PAIRS)
    if found is None:
        raise ApiError(
            400,
            "gds.too_many_pairs",
            f"{call.procedure}: more than {MOST_PAIRS} pairs of nodes have a path between them, "
            "the most one call answers: choose fewer nodes with nodeLabels or relationshipTypes, "
            "or name the nodes to gds.shortestPath.dijkstra",
            procedure=call.procedure,
            most=MOST_PAIRS,
        )
    return Found(
        {
            "sourceNodeId": found.sources,
            "targetNodeId": found.targets,
            "distance": found.distances,
        }
    )


all_shortest_paths_stream: Mode = Relating("allShortestPaths", WEIGHTED, _all_pairs).stream


def _spanning_tree(call: Call) -> Found:
    if str(call.config["objective"]).lower() not in ("minimum", "maximum"):
        raise call.refused("objective", "'minimum' or 'maximum'")
    source = _source(call)
    tree = paths.spanning_tree(call.graph, source)
    weights = np.where(tree.nodes == source, 0.0, 1.0)
    joined = tree.nodes != source
    return Found(
        {"nodeId": tree.nodes, "parentId": tree.parents, "weight": weights},
        relationships=Relationships(tree.parents[joined], tree.nodes[joined], weights[joined]),
        summary={"effectiveNodeCount": len(tree.nodes), "totalWeight": float(weights.sum())},
    )


_SPANNING_TREE = Relating(
    "spanningTree",
    {**WEIGHTED, "sourceNode": None, "objective": "minimum"},
    _spanning_tree,
    measured=None,
    names_property=True,
    undirected_only=True,
)
spanning_tree_stream = _SPANNING_TREE.stream
spanning_tree_stats = _SPANNING_TREE.stats
spanning_tree_mutate = _SPANNING_TREE.mutate


# --- similarity --------------------------------------------------------------------------------------


def _alike(pairs: list[similarity.Pair], summary: dict[str, Any]) -> Found:
    return Found(
        {
            "node1": [a for a, _b, _alike in pairs],
            "node2": [b for _a, b, _alike in pairs],
            "similarity": [alike for _a, _b, alike in pairs],
        },
        relationships=Relationships.of(pairs),
        summary={**summary, "similarityPairs": len(pairs)},
    )


def _similarities(found: Found) -> dict[str, Any]:
    values = found.columns["similarity"]
    held = algorithms.distribution(values, algorithms.SIMILARITY_PERCENTILES)
    if held:
        held["stdDev"] = statistics.pstdev(values)
    return {"similarityDistribution": held}


_SET_METRICS = {
    "JACCARD": similarity.jaccard,
    "OVERLAP": similarity.overlap,
    "COSINE": similarity.cosine,
}


def _set_metric(call: Call) -> similarity.SetMetric:
    asked = call.config["similarityMetric"]
    if isinstance(asked, str) and asked.upper() in _SET_METRICS:
        return _SET_METRICS[asked.upper()]
    if isinstance(asked, dict) and [str(k).upper() for k in asked] == ["TVERSKY_INDEX"]:
        (given,) = asked.values()
        if (
            isinstance(given, dict)
            and set(given) == {"alpha", "beta"}
            and all(
                isinstance(v, (int, float)) and not isinstance(v, bool) and v >= 0
                for v in given.values()
            )
        ):
            return similarity.tversky(given["alpha"], given["beta"])
    raise call.refused(
        "similarityMetric",
        f"one of {', '.join(_SET_METRICS)}, or {{TVERSKY_INDEX: {{alpha, beta}}}} with two numbers "
        "of at least 0",
    )


def _node_similarity(call: Call) -> Found:
    for top, bottom, both in (
        ("topK", "bottomK", {"topK", "bottomK"} <= call.named),
        ("topN", "bottomN", bool(call.config["topN"] and call.config["bottomN"])),
    ):
        if both:
            raise ApiError(
                400,
                "gds.similarity_limits",
                f"{call.procedure}: Invalid parameter combination: {top} combined with {bottom}",
                procedure=call.procedure,
            )
    if not isinstance(call.config["useComponents"], bool):
        raise call.refused("useComponents", "true or false")  # it changes no answer
    least = "bottomK" in call.named
    bottom = call.whole("bottomN", 0)
    limits = similarity.Limits(
        call.whole("bottomK" if least else "topK", 1),
        bottom or call.whole("topN", 0),
        per_node_bottom=least,
        in_all_bottom=bool(bottom),
    )
    compared, pairs = similarity.node_similarity(
        call.graph,
        _set_metric(call),
        call.number("similarityCutoff"),
        (call.whole("degreeCutoff", 1), call.whole("upperDegreeCutoff", 1)),
        limits,
    )
    return _alike(pairs, {"nodesCompared": compared})


_NODE_SIMILARITY = Relating(
    "nodeSimilarity",
    {
        **WEIGHTED,
        "similarityCutoff": 1e-42,
        "degreeCutoff": 1,
        "upperDegreeCutoff": 2**31 - 1,
        "topK": 10,
        "bottomK": 10,
        "topN": 0,
        "bottomN": 0,
        "similarityMetric": "JACCARD",
        "useComponents": False,
    },
    _node_similarity,
    _similarities,
    names_property=True,
    stats_only=("similarityPairs",),
)
node_similarity_stream = _NODE_SIMILARITY.stream
node_similarity_stats = _NODE_SIMILARITY.stats
node_similarity_mutate = _NODE_SIMILARITY.mutate


def _compared_properties(call: Call) -> list[tuple[str, str]]:
    """Each property compared and its metric: a name, a map of names to metrics, or a list of
    them."""
    given = call.config["nodeProperties"]
    if not given:
        raise _missing(call, "nodeProperties")
    out: dict[str, str] = {}
    for entry in given if isinstance(given, list) else [given]:
        named = {entry: "DEFAULT"} if isinstance(entry, str) else entry
        if not isinstance(named, dict) or not all(isinstance(m, str) for m in named.values()):
            raise call.refused(
                "nodeProperties",
                "a property, a map of properties to their metrics, or a list of these",
            )
        out |= {str(name): metric.upper() for name, metric in named.items()}
    return list(out.items())


def _property_rows(call: Call, prop: str, metric: str) -> similarity.Row:
    values = call.graph.property(prop)
    for node, value in zip(call.graph, values):
        if value is None or value is MISSING:
            raise ApiError(
                400,
                "gds.node_property_missing",
                f"{call.procedure}: Missing node property `{prop}` for node with id {node}. A "
                "projection made by gds.graph.project.cypher holds each further column of its "
                "node query as a property",
                procedure=call.procedure,
                property=prop,
                id=node,
            )
    try:
        return similarity.row_of(values, metric)
    except similarity.NoMetric as exc:
        raise ApiError(
            400,
            "gds.similarity_metric",
            f"{call.procedure}: metric {metric} of property `{prop}`, which holds {exc.takes}",
            procedure=call.procedure,
            property=prop,
            metric=metric,
        ) from exc


def _knn(call: Call) -> Found:
    compared = _compared_properties(call)
    top, cutoff = call.whole("topK", 1), call.number("similarityCutoff")
    nodes = list(call.graph)
    rows = [_property_rows(call, prop, metric) for prop, metric in compared]
    pairs = similarity.nearest(nodes, rows, top, cutoff)
    return _alike(
        pairs,
        {
            "nodesCompared": len(nodes),
            # Every two nodes are compared, once, so the search ends where it converges.
            "ranIterations": 1,
            "didConverge": True,
            "nodePairsConsidered": len(nodes) * (len(nodes) - 1),
        },
    )


_KNN = Relating(
    "knn",
    {
        "nodeProperties": None,
        "topK": 10,
        "similarityCutoff": 0.0,
        # What tunes Neo4j's search for the nearest; comparing every two nodes needs none of it.
        "sampleRate": 0.5,
        "deltaThreshold": 0.001,
        "maxIterations": 100,
        "randomJoins": 10,
        "initialSampler": "uniform",
        "randomSeed": None,
        "perturbationRate": 0.0,
    },
    _knn,
    _similarities,
    names_property=True,
    stats_only=("similarityPairs",),
)
knn_stream, knn_stats, knn_mutate = _KNN.stream, _KNN.stats, _KNN.mutate
