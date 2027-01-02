# Copyright (c) 2026 Kenneth Stott
# Canary: d9e8e66d-81ec-4c69-8222-9248ddc52b3c
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Every graph data science algorithm's whole answer over fixed graphs, its rows in their order.

``tests/fixtures/gds_answers.json.gz`` holds what they answered when a projection was a networkx graph
(REQ-2448, before 2026-12-31): the arrays a projection is held as answer the same."""

# Requirements: REQ-2448

from __future__ import annotations

import random
from typing import Any

from provisa.graph_analytics import modes, relationship_modes
from provisa.graph_analytics.catalog import Relationships
from tests.unit.gds_graphs import by_node

type Node = tuple[int, tuple[str, ...], dict[str, Any]]
type Relationship = tuple[int, int, str]


def mixed(undirected: bool) -> tuple[list[Node], list[Relationship]]:
    """40 nodes in no order of their ids, some the graph session's own (negative), of one label or
    two, holding every kind of property or none; relationships of two types, some parallel, some
    from a node to itself; and nodes with none. Each is held both ways where ``undirected``."""
    draw = random.Random(11)
    ids = [*range(500, 534), -1, -2, -3, 2**40, 2**40 + 1, 7]
    draw.shuffle(ids)
    labels = [("A",), ("B",), ("A", "B"), ("B", "A")]
    nodes: list[Node] = []
    for i, node in enumerate(ids):
        held: dict[str, Any] = {
            "whole": i % 7,
            "mixed": i if i % 2 else i / 4,
            "numbers": [i % 5, i % 3, 2],
            "vector": [i / 3, 1.0 - i, 0.5],
            "named": None if i == 4 else f"n{i}",
            "triangles": 1,
        }
        if i % 3 == 0:
            held["some"] = float(i)
        nodes.append((node, labels[i % 4], held))
    joined = ids[:36]  # the last four have no relationship
    rels: list[Relationship] = []
    for _ in range(110):
        a, b = draw.choice(joined), draw.choice(joined)
        rels.append((a, b, draw.choice("RRS")))
    rels += [rels[3], rels[3], rels[10], (joined[0], joined[0], "R"), (joined[0], joined[0], "S")]
    if undirected:
        rels = [r for a, b, kind in rels for r in ((a, b, kind), (b, a, kind))]
    return nodes, rels


FILTERS = ((["*"], ["*"]), (["A"], ["*"]), (["*"], ["S"]), (["B"], ["R"]))

#: Each algorithm of ``modes`` by its stream, the configurations it is run with, and whether it
#: runs on an undirected projection alone.
OF_NODES: list[tuple[str, list[dict[str, Any]], bool]] = [
    ("page_rank", [{}, {"maxIterations": 3}, {"tolerance": 0.05}], False),
    ("article_rank", [{}, {"dampingFactor": 0.5}], False),
    ("eigenvector", [{}, {"maxIterations": 200}], False),
    ("betweenness", [{}, {"samplingSize": 5, "samplingSeed": 3}], False),
    ("closeness", [{}, {"useWassermanFaust": True}], False),
    ("harmonic", [{}], False),
    ("degree", [{}, {"orientation": "REVERSE"}, {"orientation": "UNDIRECTED"}], False),
    ("wcc", [{}, {"consecutiveIds": True}], False),
    ("scc", [{}, {"consecutiveIds": True}], False),
    ("label_propagation", [{}, {"maxIterations": 1, "consecutiveIds": True}], False),
    ("louvain", [{}, {"includeIntermediateCommunities": True}, {"consecutiveIds": True}], False),
    ("leiden", [{}, {"randomSeed": 9, "includeIntermediateCommunities": True}], True),
    ("triangle_count", [{}, {"maxDegree": 6}, {"labelFilter": ["B"]}], True),
    ("local_clustering_coefficient", [{}, {"triangleCountProperty": "triangles"}], True),
    ("k_core", [{}], True),
]


def _of_pairs(first: int, last: int) -> list[tuple[str, list[dict[str, Any]], bool]]:
    """The same of ``relationship_modes``; ``first`` and ``last``: two nodes the graph holds."""
    return [
        ("bfs", [{"sourceNode": first}, {"sourceNode": first, "maxDepth": 2}], False),
        ("dfs", [{"sourceNode": first}, {"sourceNode": first, "targetNodes": last}], False),
        ("dijkstra", [{"sourceNode": first, "targetNodes": last}], False),
        ("all_shortest_paths", [{}], False),
        ("spanning_tree", [{"sourceNode": first}], True),
        (
            "node_similarity",
            [{}, {"topK": 1, "similarityMetric": "OVERLAP"}, {"bottomK": 2, "topN": 6}],
            False,
        ),
        (
            "knn",
            [
                {"nodeProperties": "whole", "topK": 3},
                {"nodeProperties": ["mixed", {"numbers": "OVERLAP"}], "topK": 2},
                {"nodeProperties": {"vector": "COSINE"}, "topK": 2},
                {"nodeProperties": "vector", "similarityCutoff": 0.3},
            ],
            False,
        ),
    ]


def _plain(value: Any) -> Any:
    """``value`` as JSON gives it back, a map whose keys are numbers its pairs."""
    if isinstance(value, dict):
        if any(isinstance(k, int) for k in value):
            return [[k, _plain(v)] for k, v in value.items()]
        return {k: _plain(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(v) for v in value]
    return value


def _joined(held: Relationships) -> list[tuple[int, int, float | None]]:
    sources, targets = held.sources.tolist(), held.targets.tolist()
    values = [None] * len(sources) if held.values is None else held.values.tolist()
    return list(zip(sources, targets, values, strict=True))


def answers(chosen: Any, undirected: bool) -> dict[str, Any]:
    """Every answer over one graph: ``chosen(node labels, relationship types)`` is what an
    algorithm runs over."""
    out: dict[str, Any] = {}
    for node_labels, types in FILTERS:
        graph = chosen(node_labels, types)
        kept = list(graph)
        of_pairs = _of_pairs(kept[0], kept[5])
        for module, runs in ((modes, OF_NODES), (relationship_modes, of_pairs)):
            for name, configs, undirected_only in runs:
                if undirected_only and not undirected:
                    continue
                algorithm = getattr(module, f"{name}_stream").__self__
                for config in configs:
                    call = modes.Call(
                        name,
                        graph,
                        {**modes.CONFIG, **algorithm.config, **config},
                        undirected,
                        frozenset(config),
                    )
                    found = algorithm.compute(call)
                    said = (
                        [
                            by_node(graph, found.values),
                            found.summary,
                            {column: by_node(graph, of) for column, of in found.beside.items()},
                            None if found.mutates is None else by_node(graph, found.mutates),
                        ]
                        if module is modes
                        else [
                            found.rows(),
                            [[w.nodes, w.kind, w.costs] for w in found.walks or ()],
                            _joined(found.relationships),
                            found.summary,
                        ]
                    )
                    key = f"{name} {config} {node_labels} {types}"
                    out[key] = _plain(said)
    return out
