# Copyright (c) 2026 Kenneth Stott
# Canary: 20a172f3-1435-4eb4-ac1f-e1aa1e39f742
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The Graph Data Science algorithms as built-in commands (REQ-2448), each under its Neo4j name,
configuration keys, defaults and result columns (core/apoc_commands.yaml), in four modes:
``stream`` answers a row for each node, ``stats`` one row of the run, ``mutate`` that row with
each node's value set as ``mutateProperty`` in the projection, and ``write`` that row with each
node's value set as ``writeProperty`` on the node itself, held in the caller's graph session
(:mod:`.write_back`). The algorithms that answer pairs of nodes or paths are in
:mod:`.relationship_modes`.

An :class:`Algorithm` states what differs between them; the modes are the same for all. A
configuration key that only tunes how Neo4j does the work (``concurrency``, ``jobId``,
``logProgress``) is read and changes no answer. One that reads a relationship weight, a seed or a
node weight is refused by name: a projection holds the graph's structure.
"""

# Requirements: REQ-2448

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any

import numpy as np

from provisa.api.errors import ApiError
from provisa.graph_analytics import algorithms, catalog, communities, projection, write_back
from provisa.graph_analytics.arrays import Column, View, column_of, numbers, off_the_loop

CONFIG: dict[str, Any] = {
    "nodeLabels": ["*"],
    "relationshipTypes": ["*"],
    "concurrency": 4,
    "jobId": None,
    "logProgress": True,
}
WEIGHTED = {"relationshipWeightProperty": None}
_CONSECUTIVE = {"consecutiveIds": False}
_ITERATED = {"maxIterations": 20, "tolerance": 0.0000001, "sourceNodes": [], "scaler": None}
_LEVELLED = {
    "seedProperty": None,
    "maxLevels": 10,
    "tolerance": 0.0001,
    "includeIntermediateCommunities": False,
}

#: The keys that read a property a projection does not hold.
_READS_PROPERTY = (
    "relationshipWeightProperty",
    "nodeWeightProperty",
    "seedProperty",
    "threshold",
)

#: The keys that name what a mode sets, each mandatory in it, and the code of its refusal.
_MANDATORY = {
    "mutateProperty": "gds.mutate_property_missing",
    "writeProperty": "gds.write_property_missing",
    "mutateRelationshipType": "gds.mutate_relationship_type_missing",
}


class Clock:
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


@dataclass(frozen=True)
class Call:
    """What an algorithm runs over."""

    procedure: str
    graph: View
    config: dict[str, Any]
    #: Whether every relationship type it reads was projected UNDIRECTED.
    undirected: bool
    #: The configuration keys the call gives, beside those it leaves at their defaults.
    named: frozenset[str] = frozenset()

    def refused(self, key: str, takes: str) -> ApiError:
        return ApiError(
            400,
            "gds.configuration_value",
            f"{self.procedure}: {key} is {takes}, not {self.config[key]!r}",
            procedure=self.procedure,
            key=key,
        )

    def whole(self, key: str, least: int) -> int:
        value = self.config[key]
        if not isinstance(value, int) or isinstance(value, bool) or value < least:
            raise self.refused(key, f"a whole number of at least {least}")
        return value

    def number(self, key: str) -> float:
        value = self.config[key]
        if not isinstance(value, (int, float)) or isinstance(value, bool) or value < 0:
            raise self.refused(key, "a number of at least 0")
        return float(value)

    def damping(self) -> float:
        value = self.config["dampingFactor"]
        if not isinstance(value, (int, float)) or not 0 <= value < 1:
            raise self.refused("dampingFactor", "at least 0 and less than 1")
        return float(value)


async def opened(
    procedure: str, args: dict, state: Any, config: dict[str, Any], *, undirected_only: bool
) -> tuple[catalog.Projection, Call, Clock]:
    """The projection ``args`` names and what ``procedure`` runs over in it: its configuration
    (``config`` its own keys, beside those every algorithm has) and the graph its filters keep."""
    given = _configured(procedure, args.get("configuration"), {**CONFIG, **config})
    clock = Clock()
    held = await catalog.get(state, str(args["graphName"]))
    with clock.phase("preProcessingMillis"):
        types = as_list(given["relationshipTypes"])
        graph = algorithms.subgraph(held, procedure, as_list(given["nodeLabels"]), types)
        directed = [
            kind
            for kind, orientation in held.orientations.items()
            if orientation != "UNDIRECTED" and ("*" in types or kind in types)
        ]
    if undirected_only and directed:
        raise ApiError(
            400,
            "gds.undirected_only",
            f"{procedure} requires relationship projections to be UNDIRECTED. "
            f"Projected otherwise: {', '.join(repr(d) for d in sorted(directed))}.",
            procedure=procedure,
            relationships=sorted(directed),
        )
    named = frozenset(args.get("configuration") or {})
    return held, Call(procedure, graph, given, not directed, named), clock


@dataclass(frozen=True)
class Answer:
    """An algorithm's answer: a value for each node of the graph it ran over, in its order, and
    what else its modes say."""

    values: np.ndarray
    #: Columns of the stats and mutate row.
    summary: dict[str, Any] = field(default_factory=dict)
    #: Further columns of the stream, each a value for each node.
    beside: dict[str, Sequence[Any]] = field(default_factory=dict)
    #: What mutate and write set, where that is not ``values``.
    mutates: Sequence[Any] | None = None

    @classmethod
    def by_node(cls, graph: View, values: dict[int, Any], **also: Any) -> Answer:
        """``values`` by the id of each node, as Louvain and the others not in Rust answer."""
        return cls(np.array([values[node] for node in graph]), **also)


Mode = Callable[[dict, Any, str], Awaitable[list[dict]]]


@dataclass(frozen=True)
class Algorithm:
    """One algorithm: its Neo4j name, its configuration beside the keys every one has, the column
    its stream answers a node's value in, and how it is computed."""

    name: str
    column: str
    config: dict[str, Any]
    compute: Callable[[Call], Answer]
    #: The stats and mutate columns worked out from the answer (``postProcessingMillis``).
    measured: Callable[[Answer], dict[str, Any]]
    #: The stream's key for the size below which a group's nodes are left out.
    least_size: str | None = None
    undirected_only: bool = False
    #: Columns Neo4j answers in stats and not in mutate.
    stats_only: tuple[str, ...] = ()

    def modes(self) -> tuple[Mode, Mode, Mode, Mode]:
        """Its stream, stats, mutate and write procedures."""
        return self._stream, self._stats, self._mutate, self._write

    async def _run(
        self, args: dict, state: Any, mode: str, extra: dict[str, Any]
    ) -> tuple[catalog.Projection, Call, Answer, Clock]:
        held, call, clock = await opened(
            f"gds.{self.name}.{mode}",
            args,
            state,
            {**self.config, **extra},
            undirected_only=self.undirected_only,
        )
        with clock.phase("computeMillis"):
            # Off the event loop: some of these take a time that grows with nodes x relationships.
            answer = await off_the_loop(lambda: self.compute(call), call.graph)
        return held, call, answer, clock

    async def _stream(self, args: dict, state: Any, _role: str) -> list[dict]:
        extra = {self.least_size: 0} if self.least_size else {}
        _held, call, answer, _clock = await self._run(args, state, "stream", extra)
        return await asyncio.to_thread(self._rows, call, answer)

    def _rows(self, call: Call, answer: Answer) -> list[dict]:
        kept = self._large_enough(call, answer.values)
        columns = {
            "nodeId": call.graph.ids[kept].tolist(),
            self.column: answer.values[kept].tolist(),
            **{name: [held[i] for i in kept] for name, held in answer.beside.items()},
        }
        return [dict(zip(columns, row)) for row in zip(*columns.values(), strict=True)]

    def _large_enough(self, call: Call, values: np.ndarray) -> np.ndarray:
        """Where ``values`` are, without those of the groups below the size asked for."""
        if self.least_size is None:
            return np.arange(len(values))
        least = call.whole(self.least_size, 0)
        _groups, of, sizes = np.unique(values, return_inverse=True, return_counts=True)
        return np.flatnonzero(sizes[of] >= least)

    def _summed(self, call: Call, answer: Answer, clock: Clock) -> dict[str, Any]:
        with clock.phase("postProcessingMillis"):
            measured = self.measured(answer)
        return {**answer.summary, **measured, "configuration": call.config}

    async def _stats(self, args: dict, state: Any, _role: str) -> list[dict]:
        _held, call, answer, clock = await self._run(args, state, "stats", {})
        row = await asyncio.to_thread(self._summed, call, answer, clock)
        return [{**row, **clock.millis}]

    async def _mutate(self, args: dict, state: Any, _role: str) -> list[dict]:
        held, call, answer, clock = await self._run(args, state, "mutate", {"mutateProperty": None})
        row = await asyncio.to_thread(self._summed, call, answer, clock)
        with clock.phase("mutateMillis"):
            row["nodePropertiesWritten"] = await catalog.mutate(
                state,
                call.procedure,
                held,
                call.config["mutateProperty"],
                call.graph.ids,
                await asyncio.to_thread(self._set, answer),
            )
        row |= clock.millis
        return [{k: v for k, v in row.items() if k not in self.stats_only}]

    def _set(self, answer: Answer) -> Column:
        """What mutate sets on each node."""
        return numbers(answer.values) if answer.mutates is None else column_of(answer.mutates)

    async def _write(self, args: dict, state: Any, role: str) -> list[dict]:
        write_back.refuse_unless_writing(f"gds.{self.name}.write")
        extra = {"writeProperty": None, "writeConcurrency": 4}
        if self.least_size:
            extra[self.least_size] = 0
        _held, call, answer, clock = await self._run(args, state, "write", extra)
        row = await asyncio.to_thread(self._summed, call, answer, clock)
        kept = await asyncio.to_thread(self._large_enough, call, answer.values)
        # What mutate sets, as Neo4j writes it: each level's community, with
        # includeIntermediateCommunities, for the nodes of a group large enough at the last.
        values = (
            answer.values[kept].tolist()
            if answer.mutates is None
            else [answer.mutates[i] for i in kept]
        )
        written = dict(zip(call.graph.ids[kept].tolist(), values, strict=True))
        with clock.phase("writeMillis"):
            row["nodePropertiesWritten"] = await write_back.write(
                state, role, call.procedure, call.config["writeProperty"], written
            )
        return [{**row, **clock.millis}]


def as_list(value: Any) -> list[str]:
    return [str(v) for v in value] if isinstance(value, list) else [str(value)]


def _configured(procedure: str, given: Any, defaults: dict[str, Any]) -> dict[str, Any]:
    config = projection.configured(procedure, given, defaults)
    for key in _READS_PROPERTY:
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
            "gds.source_nodes",
            f"{procedure}: sourceNodes (scores personalised to some nodes) is not answered",
            procedure=procedure,
        )
    if config.get("scaler") not in (None, "NONE", "None"):
        raise ApiError(
            400,
            "gds.scaler",
            f"{procedure}: scaler is not answered; scores are not scaled",
            procedure=procedure,
        )
    for key, code in _MANDATORY.items():
        if key in defaults and not config[key]:
            raise ApiError(
                400,
                code,
                f"{procedure}: No value specified for the mandatory configuration parameter "
                f"`{key}`",
                procedure=procedure,
            )
    return config


# --- centrality ------------------------------------------------------------------------------------


def _centrality(answer: Answer) -> dict[str, Any]:
    return {
        "centralityDistribution": algorithms.distribution(
            answer.values, algorithms.CENTRALITY_PERCENTILES
        )
    }


def _ranked(ranked: algorithms.Ranked) -> Answer:
    return Answer(
        ranked.scores,
        {"ranIterations": ranked.ran_iterations, "didConverge": ranked.did_converge},
    )


def _page_rank(call: Call) -> Answer:
    return _ranked(
        algorithms.page_rank(
            call.graph, call.damping(), call.whole("maxIterations", 1), call.number("tolerance")
        )
    )


def _article_rank(call: Call) -> Answer:
    return _ranked(
        algorithms.article_rank(
            call.graph, call.damping(), call.whole("maxIterations", 1), call.number("tolerance")
        )
    )


def _eigenvector(call: Call) -> Answer:
    return _ranked(
        algorithms.eigenvector(call.graph, call.whole("maxIterations", 1), call.number("tolerance"))
    )


def _betweenness(call: Call) -> Answer:
    size = None if call.config["samplingSize"] is None else call.whole("samplingSize", 1)
    seed = None if call.config["samplingSeed"] is None else call.whole("samplingSeed", 0)
    found = algorithms.betweenness(call.graph, call.undirected, size, seed)
    return Answer.by_node(call.graph, found)


def _closeness(call: Call) -> Answer:
    return Answer(algorithms.closeness(call.graph, bool(call.config["useWassermanFaust"])))


def _harmonic(call: Call) -> Answer:
    return Answer(algorithms.harmonic(call.graph))


def _degree(call: Call) -> Answer:
    orientation = str(call.config["orientation"]).upper()
    if orientation not in projection.ORIENTATIONS:
        raise call.refused("orientation", f"one of {', '.join(projection.ORIENTATIONS)}")
    return Answer(call.graph.degrees(orientation))


_DAMPED = {**WEIGHTED, "dampingFactor": 0.85, **_ITERATED}

page_rank_stream, page_rank_stats, page_rank_mutate, page_rank_write = Algorithm(
    "pageRank", "score", _DAMPED, _page_rank, _centrality
).modes()
article_rank_stream, article_rank_stats, article_rank_mutate, article_rank_write = Algorithm(
    "articleRank", "score", _DAMPED, _article_rank, _centrality
).modes()
eigenvector_stream, eigenvector_stats, eigenvector_mutate, eigenvector_write = Algorithm(
    "eigenvector", "score", {**WEIGHTED, **_ITERATED}, _eigenvector, _centrality
).modes()
betweenness_stream, betweenness_stats, betweenness_mutate, betweenness_write = Algorithm(
    "betweenness",
    "score",
    {**WEIGHTED, "samplingSize": None, "samplingSeed": None},
    _betweenness,
    _centrality,
).modes()
closeness_stream, closeness_stats, closeness_mutate, closeness_write = Algorithm(
    "closeness", "score", {"useWassermanFaust": False}, _closeness, _centrality
).modes()
harmonic_stream, harmonic_stats, harmonic_mutate, harmonic_write = Algorithm(
    "closeness.harmonic",
    "score",
    {},
    _harmonic,
    _centrality,
    stats_only=("postProcessingMillis",),
).modes()
degree_stream, degree_stats, degree_mutate, degree_write = Algorithm(
    "degree", "score", {**WEIGHTED, "orientation": "NATURAL"}, _degree, _centrality
).modes()


# --- components and communities ----------------------------------------------------------------------


def _groups(what: str) -> Callable[[Answer], dict[str, Any]]:
    """How many groups the nodes are in and the distribution of their sizes, as ``what``Count and
    ``what``Distribution."""

    def measured(answer: Answer) -> dict[str, Any]:
        _groups, sizes = np.unique(answer.values, return_counts=True)
        return {
            f"{what}Count": len(sizes),
            f"{what}Distribution": algorithms.distribution(sizes, algorithms.COMPONENT_PERCENTILES),
        }

    return measured


def _wcc(call: Call) -> Answer:
    consecutive = bool(call.config["consecutiveIds"])
    return Answer(algorithms.weakly_connected_components(call.graph, consecutive))


def _scc(call: Call) -> Answer:
    consecutive = bool(call.config["consecutiveIds"])
    return Answer(algorithms.strongly_connected_components(call.graph, consecutive))


def _label_propagation(call: Call) -> Answer:
    found = communities.label_propagation(call.graph, call.whole("maxIterations", 1))
    labels = found.labels
    if call.config["consecutiveIds"]:
        ranks = {label: i for i, label in enumerate(sorted(set(labels.values())))}
        labels = {node: ranks[label] for node, label in labels.items()}
    return Answer.by_node(
        call.graph,
        labels,
        summary={"ranIterations": found.ran_iterations, "didConverge": found.did_converge},
    )


def _levelled(call: Call, found: communities.Communities, summary: dict[str, Any]) -> Answer:
    """The last level's communities, and with ``includeIntermediateCommunities`` each level's."""
    consecutive = bool(call.config["consecutiveIds"])
    levels = [algorithms.numbered(call.graph, level, consecutive) for level in found.levels]
    every = (
        [[level[node] for level in levels] for node in call.graph]
        if call.config["includeIntermediateCommunities"]
        else None
    )
    return Answer.by_node(
        call.graph,
        levels[-1],
        summary={
            "ranLevels": len(levels),
            "modularity": found.modularities[-1],
            "modularities": found.modularities,
            **summary,
        },
        beside={"intermediateCommunityIds": every or [None] * len(call.graph)},
        mutates=every,
    )


def _louvain(call: Call) -> Answer:
    if call.config["consecutiveIds"] and call.config["includeIntermediateCommunities"]:
        raise ApiError(
            400,
            "gds.consecutive_intermediate",
            f"{call.procedure}: `includeIntermediateCommunities` and the `consecutiveIds` option "
            "cannot be used at the same time.",
            procedure=call.procedure,
        )
    found = communities.louvain(
        call.graph,
        call.whole("maxLevels", 1),
        call.whole("maxIterations", 1),
        call.number("tolerance"),
    )
    return _levelled(call, found, {})


def _leiden(call: Call) -> Answer:
    # Neo4j draws anew on each call that names no randomSeed; here such a call always draws the
    # same, so it answers the same on every worker.
    seed = 0 if call.config["randomSeed"] is None else call.whole("randomSeed", 0)
    found = communities.leiden(
        call.graph,
        call.whole("maxLevels", 1),
        call.number("gamma"),
        call.number("theta"),
        call.number("tolerance"),
        seed,
    )
    return _levelled(call, found, {"nodeCount": len(call.graph), "didConverge": found.did_converge})


wcc_stream, wcc_stats, wcc_mutate, wcc_write = Algorithm(
    "wcc",
    "componentId",
    {**WEIGHTED, "seedProperty": None, "threshold": None, **_CONSECUTIVE},
    _wcc,
    _groups("component"),
    least_size="minComponentSize",
).modes()
scc_stream, scc_stats, scc_mutate, scc_write = Algorithm(
    "scc", "componentId", _CONSECUTIVE, _scc, _groups("component")
).modes()
(
    label_propagation_stream,
    label_propagation_stats,
    label_propagation_mutate,
    label_propagation_write,
) = Algorithm(
    "labelPropagation",
    "communityId",
    {
        **WEIGHTED,
        "maxIterations": 10,
        "nodeWeightProperty": None,
        "seedProperty": None,
        **_CONSECUTIVE,
    },
    _label_propagation,
    _groups("community"),
    least_size="minCommunitySize",
).modes()
louvain_stream, louvain_stats, louvain_mutate, louvain_write = Algorithm(
    "louvain",
    "communityId",
    {**WEIGHTED, **_LEVELLED, "maxIterations": 10, **_CONSECUTIVE},
    _louvain,
    _groups("community"),
    least_size="minCommunitySize",
).modes()
leiden_stream, leiden_stats, leiden_mutate, leiden_write = Algorithm(
    "leiden",
    "communityId",
    {
        **WEIGHTED,
        **_LEVELLED,
        "gamma": 1.0,
        "theta": 0.01,
        "randomSeed": None,
        **_CONSECUTIVE,
    },
    _leiden,
    _groups("community"),
    least_size="minCommunitySize",
    undirected_only=True,
).modes()


# --- triangles and cores -----------------------------------------------------------------------------


def _triangle_count(call: Call) -> Answer:
    asked = call.config["labelFilter"]
    held = {label for labels in set(call.graph.labels) for label in labels}
    if not isinstance(asked, list) or len(asked) > 3 or any(a not in held for a in map(str, asked)):
        raise call.refused(
            "labelFilter", f"a list of up to three of the labels {', '.join(sorted(held))}"
        )
    counts = algorithms.triangle_count(
        call.graph, call.whole("maxDegree", 0), [str(a) for a in asked]
    )
    return Answer(counts, {"nodeCount": len(counts)})


def _global_triangles(answer: Answer) -> dict[str, Any]:
    # A triangle is counted at each of its three nodes; a node left out answers -1.
    return {"globalTriangleCount": int(answer.values.clip(min=0).sum()) // 3}


def _local_clustering_coefficient(call: Call) -> Answer:
    prop = call.config["triangleCountProperty"]
    if prop is None:
        triangles = algorithms.triangle_count(call.graph)
    else:
        held = call.graph.column(str(prop))
        # triangleCount answers -1 for a node above its maxDegree, whose triangles it did not count.
        if held is None or held.kind != "whole" or held.held is not None:
            raise call.refused("triangleCountProperty", "a triangle count every node holds")
        triangles = np.frombuffer(held.values, dtype=np.int64)
        if (triangles < 0).any():
            raise call.refused("triangleCountProperty", "a triangle count every node holds")
    found = algorithms.local_clustering_coefficient(call.graph, triangles)
    return Answer(found, {"nodeCount": len(found)})


def _average_coefficient(answer: Answer) -> dict[str, Any]:
    held = answer.values
    return {"averageClusteringCoefficient": float(held.mean()) if len(held) else 0.0}


def _k_core(call: Call) -> Answer:
    return Answer.by_node(call.graph, algorithms.k_core(call.graph))


def _degeneracy(answer: Answer) -> dict[str, Any]:
    return {"degeneracy": int(answer.values.max(initial=0))}


triangle_count_stream, triangle_count_stats, triangle_count_mutate, triangle_count_write = (
    Algorithm(
        "triangleCount",
        "triangleCount",
        {"maxDegree": 2**63 - 1, "labelFilter": []},
        _triangle_count,
        _global_triangles,
        undirected_only=True,
    ).modes()
)
(
    local_clustering_coefficient_stream,
    local_clustering_coefficient_stats,
    local_clustering_coefficient_mutate,
    local_clustering_coefficient_write,
) = Algorithm(
    "localClusteringCoefficient",
    "localClusteringCoefficient",
    {"triangleCountProperty": None},
    _local_clustering_coefficient,
    _average_coefficient,
    undirected_only=True,
).modes()
k_core_stream, k_core_stats, k_core_mutate, k_core_write = Algorithm(
    "kcore", "coreValue", {}, _k_core, _degeneracy, undirected_only=True
).modes()
