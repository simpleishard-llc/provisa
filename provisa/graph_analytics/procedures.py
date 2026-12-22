# Copyright (c) 2026 Kenneth Stott
# Canary: a3dca855-5900-4062-8b61-677e103d029d
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The Graph Data Science procedures as built-in commands (REQ-2448), each under its Neo4j name,
signature, configuration keys and result columns (core/apoc_commands.yaml): the graph catalog
(``gds.graph.project``, ``gds.graph.project.cypher``, ``gds.graph.list``, ``gds.graph.drop``) and
PageRank and weakly connected components in their stream, stats and mutate modes.

A configuration key that only tunes how Neo4j does the work (``concurrency``, ``jobId``,
``logProgress``) is read and changes no answer. One that reads a property the projection does not
hold (a relationship weight, a seed) is refused by name: a projection holds the graph's structure.
"""

# Requirements: REQ-2448

from __future__ import annotations

import time
from contextlib import contextmanager
from typing import Any

from provisa.api.errors import ApiError
from provisa.graph_analytics import algorithms, catalog, projection
from provisa.graph_analytics.catalog import Projection

#: The database a projection is answered as held in: the one a Bolt client is served by default.
_DATABASE = "neo4j"

_ALGORITHM_CONFIG: dict[str, Any] = {
    "nodeLabels": ["*"],
    "relationshipTypes": ["*"],
    "concurrency": 4,
    "jobId": None,
    "logProgress": True,
    "relationshipWeightProperty": None,
}
_PAGE_RANK_CONFIG: dict[str, Any] = {
    **_ALGORITHM_CONFIG,
    "dampingFactor": 0.85,
    "maxIterations": 20,
    "tolerance": 0.0000001,
    "sourceNodes": [],
    "scaler": None,
}
_WCC_CONFIG: dict[str, Any] = {
    **_ALGORITHM_CONFIG,
    "seedProperty": None,
    "threshold": None,
    "consecutiveIds": False,
}
#: The keys a mode adds to its algorithm's.
_MUTATE = {"mutateProperty": None}


class _Clock:
    """The milliseconds each phase of a procedure took, as its answer reports them."""

    def __init__(self) -> None:
        self.millis: dict[str, int] = {}

    @contextmanager
    def phase(self, name: str) -> Any:
        start = time.perf_counter()
        try:
            yield
        finally:
            self.millis[name] = round((time.perf_counter() - start) * 1000)


def _config(procedure: str, given: Any, defaults: dict[str, Any]) -> dict[str, Any]:
    config = projection.configured(procedure, given, defaults)
    for key in ("relationshipWeightProperty", "seedProperty", "threshold"):
        if config.get(key) is not None:
            raise ApiError(
                400,
                "gds.not_projected",
                f"{procedure}: {key} reads a property; a projection holds the graph's "
                "structure only",
                procedure=procedure,
                key=key,
            )
    if config.get("sourceNodes"):
        raise ApiError(
            400,
            "gds.personalised_page_rank",
            f"{procedure}: sourceNodes (personalised PageRank) is not answered",
            procedure=procedure,
        )
    if config.get("scaler") not in (None, "NONE", "None"):
        raise ApiError(
            400,
            "gds.scaler",
            f"{procedure}: scaler is not answered; scores are networkx's",
            procedure=procedure,
        )
    if "mutateProperty" in defaults and not config["mutateProperty"]:
        raise ApiError(
            400,
            "gds.mutate_property_missing",
            f"{procedure}: No value specified for the mandatory configuration parameter "
            "`mutateProperty`",
            procedure=procedure,
        )
    return config


def _labels(value: Any) -> list[str]:
    return [str(v) for v in value] if isinstance(value, list) else [str(value)]


def _graph_of(state: Any, procedure: str, graph_name: str, config: dict, clock: _Clock) -> Any:
    held = catalog.get(state, graph_name)
    with clock.phase("preProcessingMillis"):
        return held, algorithms.subgraph(
            held, procedure, _labels(config["nodeLabels"]), _labels(config["relationshipTypes"])
        )


def _mutated(
    held: Projection, procedure: str, prop: str, values: dict[str, Any], clock: _Clock
) -> int:
    """Each of ``values`` set as node property ``prop`` of the projection; refused by name when
    the projection holds that property already, as Neo4j refuses it."""
    nodes = held.graph.nodes
    if any(prop in nodes[n]["properties"] for n in nodes):
        raise ApiError(
            409,
            "gds.property_exists",
            f"{procedure}: Node property `{prop}` already exists in the in-memory graph.",
            procedure=procedure,
            property=prop,
        )
    with clock.phase("mutateMillis"):
        for node, value in values.items():
            nodes[node]["properties"][prop] = value
        held.touched()
    return len(values)


# --- the catalog -------------------------------------------------------------------------------


def _project_millis(start: float) -> int:
    return round((time.perf_counter() - start) * 1000)


async def graph_project(args: dict, state: Any, role: str) -> list[dict]:
    """``gds.graph.project(graphName, nodeProjection, relationshipProjection, configuration)``."""
    start = time.perf_counter()
    name = str(args["graphName"])
    catalog.names(state)  # the caller's graph session, bound, before anything is read
    held = await projection.project(
        state,
        role,
        name,
        args["nodeProjection"],
        args["relationshipProjection"],
        args.get("configuration"),
    )
    catalog.add(state, held)
    return [
        {
            "nodeProjection": held.projected["nodeProjection"],
            "relationshipProjection": held.projected["relationshipProjection"],
            "graphName": name,
            "nodeCount": held.graph.number_of_nodes(),
            "relationshipCount": held.graph.number_of_edges(),
            "projectMillis": _project_millis(start),
        }
    ]


async def graph_project_cypher(args: dict, state: Any, role: str) -> list[dict]:
    """``gds.graph.project.cypher(graphName, nodeQuery, relationshipQuery, configuration)``."""
    start = time.perf_counter()
    name = str(args["graphName"])
    catalog.names(state)
    held = await projection.project_cypher(
        state,
        role,
        name,
        str(args["nodeQuery"]),
        str(args["relationshipQuery"]),
        args.get("configuration"),
    )
    catalog.add(state, held)
    return [
        {
            "nodeQuery": held.projected["nodeQuery"],
            "relationshipQuery": held.projected["relationshipQuery"],
            "graphName": name,
            "nodeCount": held.graph.number_of_nodes(),
            "relationshipCount": held.graph.number_of_edges(),
            "projectMillis": _project_millis(start),
        }
    ]


def _schema(held: Projection) -> tuple[dict, dict]:
    """The projection's schema, and its schema with each relationship type's orientation."""
    nodes: dict[str, dict[str, str]] = {}
    for _node, data in held.graph.nodes(data=True):
        for label in data["labels"]:
            props = nodes.setdefault(label, {})
            for prop, value in data["properties"].items():
                props[prop] = "Float" if isinstance(value, float) else "Integer"
    relationships = {kind: {} for kind in held.orientations}
    oriented = {
        kind: {
            "direction": "UNDIRECTED" if orientation == "UNDIRECTED" else "DIRECTED",
            "properties": {},
        }
        for kind, orientation in held.orientations.items()
    }
    return (
        {"nodes": nodes, "relationships": relationships, "graphProperties": {}},
        {"nodes": nodes, "relationships": oriented, "graphProperties": {}},
    )


def _listed(held: Projection, *, degrees: bool) -> dict[str, Any]:
    """One projection as gds.graph.list answers it (gds.graph.drop: without its degrees)."""
    graph = held.graph
    n = graph.number_of_nodes()
    m = graph.number_of_edges()
    schema, oriented = _schema(held)
    row: dict[str, Any] = {
        "graphName": held.name,
        "database": _DATABASE,
        "databaseLocation": "local",
        "configuration": {**held.configuration, **held.projected},
        "nodeCount": n,
        "relationshipCount": m,
        "schema": schema,
        "schemaWithOrientation": oriented,
    }
    if degrees:
        row["degreeDistribution"] = algorithms.distribution(
            [float(d) for _, d in graph.out_degree()], algorithms.CENTRALITY_PERCENTILES
        )
    row |= {
        "density": m / (n * (n - 1)) if n > 1 else 0.0,
        "creationTime": held.created.isoformat(),
        "modificationTime": held.modified.isoformat(),
        # Neo4j's own estimate of the size it holds a graph in; it has no counterpart in networkx.
        "sizeInBytes": -1,
        "memoryUsage": "",
    }
    return row


async def graph_list(args: dict, state: Any, _role: str) -> list[dict]:
    """``gds.graph.list(graphName)``: the caller's projections, or the one named."""
    name = args.get("graphName")
    held = catalog.names(state)
    named = held if name in (None, "") else [n for n in held if n == name]
    return [_listed(catalog.get(state, n), degrees=True) for n in named]


async def graph_drop(args: dict, state: Any, _role: str) -> list[dict]:
    """``gds.graph.drop(graphName, failIfMissing, dbName, username)``: each projection named is
    let go; one the caller does not hold is refused by name unless ``failIfMissing`` is false."""
    names = _labels(args["graphName"])
    fail = args.get("failIfMissing", True)
    if fail:
        for name in names:
            catalog.get(state, name)
    out: list[dict] = []
    for name in names:
        held = catalog.drop(state, name)
        if held is not None:
            out.append(_listed(held, degrees=False))
    return out


# --- PageRank ------------------------------------------------------------------------------------


def _page_rank(
    args: dict, state: Any, procedure: str, defaults: dict
) -> tuple[Projection, algorithms.PageRank, dict, _Clock]:
    config = _config(procedure, args.get("configuration"), defaults)
    damping = config["dampingFactor"]
    if not isinstance(damping, (int, float)) or not 0 <= damping < 1:
        raise ApiError(
            400,
            "gds.damping_factor",
            f"{procedure}: dampingFactor is at least 0 and less than 1, not {damping!r}",
            procedure=procedure,
        )
    iterations = config["maxIterations"]
    if not isinstance(iterations, int) or isinstance(iterations, bool) or iterations < 1:
        raise ApiError(
            400,
            "gds.max_iterations",
            f"{procedure}: maxIterations is a whole number of at least 1, not {iterations!r}",
            procedure=procedure,
        )
    clock = _Clock()
    held, graph = _graph_of(state, procedure, str(args["graphName"]), config, clock)
    with clock.phase("computeMillis"):
        ranked = algorithms.page_rank(graph, float(damping), iterations, float(config["tolerance"]))
    return held, ranked, config, clock


def _centrality(ranked: algorithms.PageRank, clock: _Clock) -> dict:
    with clock.phase("postProcessingMillis"):
        return algorithms.distribution(
            list(ranked.scores.values()), algorithms.CENTRALITY_PERCENTILES
        )


async def page_rank_stream(args: dict, state: Any, _role: str) -> list[dict]:
    """``gds.pageRank.stream(graphName, configuration)``: each node's score."""
    _held, ranked, _settings, _clock = _page_rank(
        args, state, "gds.pageRank.stream", _PAGE_RANK_CONFIG
    )
    return [{"nodeId": node, "score": score} for node, score in ranked.scores.items()]


async def page_rank_stats(args: dict, state: Any, _role: str) -> list[dict]:
    """``gds.pageRank.stats(graphName, configuration)``: the run and its score distribution."""
    _held, ranked, config, clock = _page_rank(args, state, "gds.pageRank.stats", _PAGE_RANK_CONFIG)
    distribution = _centrality(ranked, clock)
    return [
        {
            "ranIterations": ranked.ran_iterations,
            "didConverge": ranked.did_converge,
            "preProcessingMillis": clock.millis["preProcessingMillis"],
            "computeMillis": clock.millis["computeMillis"],
            "postProcessingMillis": clock.millis["postProcessingMillis"],
            "centralityDistribution": distribution,
            "configuration": config,
        }
    ]


async def page_rank_mutate(args: dict, state: Any, _role: str) -> list[dict]:
    """``gds.pageRank.mutate(graphName, configuration)``: each node's score set as
    ``mutateProperty`` in the projection."""
    procedure = "gds.pageRank.mutate"
    held, ranked, config, clock = _page_rank(
        args, state, procedure, {**_PAGE_RANK_CONFIG, **_MUTATE}
    )
    distribution = _centrality(ranked, clock)
    written = _mutated(held, procedure, config["mutateProperty"], ranked.scores, clock)
    return [
        {
            "nodePropertiesWritten": written,
            "ranIterations": ranked.ran_iterations,
            "didConverge": ranked.did_converge,
            "preProcessingMillis": clock.millis["preProcessingMillis"],
            "computeMillis": clock.millis["computeMillis"],
            "postProcessingMillis": clock.millis["postProcessingMillis"],
            "mutateMillis": clock.millis["mutateMillis"],
            "centralityDistribution": distribution,
            "configuration": config,
        }
    ]


# --- weakly connected components ---------------------------------------------------------------


def _wcc(
    args: dict, state: Any, procedure: str, defaults: dict
) -> tuple[Projection, dict[str, int], dict, _Clock]:
    config = _config(procedure, args.get("configuration"), defaults)
    clock = _Clock()
    held, graph = _graph_of(state, procedure, str(args["graphName"]), config, clock)
    with clock.phase("computeMillis"):
        components = algorithms.weakly_connected_components(graph, bool(config["consecutiveIds"]))
    return held, components, config, clock


def _sizes(components: dict[str, int]) -> dict[int, int]:
    sizes: dict[int, int] = {}
    for component in components.values():
        sizes[component] = sizes.get(component, 0) + 1
    return sizes


def _component_distribution(components: dict[str, int], clock: _Clock) -> tuple[int, dict]:
    with clock.phase("postProcessingMillis"):
        sizes = _sizes(components)
        return len(sizes), algorithms.distribution(
            [float(s) for s in sizes.values()], algorithms.COMPONENT_PERCENTILES
        )


async def wcc_stream(args: dict, state: Any, _role: str) -> list[dict]:
    """``gds.wcc.stream(graphName, configuration)``: each node's component, the nodes of a
    component smaller than ``minComponentSize`` left out."""
    _held, components, config, _clock = _wcc(
        args, state, "gds.wcc.stream", {**_WCC_CONFIG, "minComponentSize": 0}
    )
    sizes = _sizes(components)
    least = int(config["minComponentSize"])
    return [
        {"nodeId": node, "componentId": component}
        for node, component in components.items()
        if sizes[component] >= least
    ]


async def wcc_stats(args: dict, state: Any, _role: str) -> list[dict]:
    """``gds.wcc.stats(graphName, configuration)``: how many components, and their sizes."""
    _held, components, config, clock = _wcc(args, state, "gds.wcc.stats", _WCC_CONFIG)
    count, distribution = _component_distribution(components, clock)
    return [
        {
            "componentCount": count,
            "preProcessingMillis": clock.millis["preProcessingMillis"],
            "computeMillis": clock.millis["computeMillis"],
            "postProcessingMillis": clock.millis["postProcessingMillis"],
            "componentDistribution": distribution,
            "configuration": config,
        }
    ]


async def wcc_mutate(args: dict, state: Any, _role: str) -> list[dict]:
    """``gds.wcc.mutate(graphName, configuration)``: each node's component set as
    ``mutateProperty`` in the projection."""
    procedure = "gds.wcc.mutate"
    held, components, config, clock = _wcc(args, state, procedure, {**_WCC_CONFIG, **_MUTATE})
    count, distribution = _component_distribution(components, clock)
    written = _mutated(held, procedure, config["mutateProperty"], components, clock)
    return [
        {
            "componentCount": count,
            "nodePropertiesWritten": written,
            "preProcessingMillis": clock.millis["preProcessingMillis"],
            "computeMillis": clock.millis["computeMillis"],
            "mutateMillis": clock.millis["mutateMillis"],
            "postProcessingMillis": clock.millis["postProcessingMillis"],
            "componentDistribution": distribution,
            "configuration": config,
        }
    ]
