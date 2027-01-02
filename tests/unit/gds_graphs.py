# Copyright (c) 2026 Kenneth Stott
# Canary: 349777f6-0005-4cd4-94d8-c93062824bf3
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A projected graph (REQ-2448) made from a networkx graph, and read back as plain Python: what the
gds tests build their graphs in, and check them with. A node carries ``labels`` and ``properties``,
a relationship ``type``; one that says none is a ``Node`` or a ``LINK`` with none."""

# Requirements: REQ-2448

from __future__ import annotations

from collections.abc import Iterable, Sequence
from functools import cached_property
from typing import Any

import networkx as nx
import numpy as np

from provisa._encoders import graph as compiled
from provisa.graph_analytics.arrays import MISSING, Column, View, column_of, values_of


def _ids(nodes: Iterable[int]) -> np.ndarray:
    return np.array([*nodes], dtype=np.int64)


def _numbered(values: list[Any]) -> tuple[list[Any], np.ndarray]:
    known = list(dict.fromkeys(values))
    return known, np.array([known.index(v) for v in values], dtype=np.uint32)


def compiled_graph(graph: nx.MultiDiGraph) -> compiled.Graph:
    """``graph``, whose nodes are ids, as a projection holds it."""
    building = compiled.Builder()
    held = [data for _node, data in graph.nodes(data=True)]
    building.rows(_ids(graph), *_numbered([tuple(d.get("labels", ("Node",))) for d in held]))
    edges = list(graph.edges(data="type", default="LINK"))
    building.relate(
        _ids(source for source, _target, _type in edges),
        _ids(target for _source, target, _type in edges),
        *_numbered([kind for _source, _target, kind in edges]),
        "NATURAL",
    )
    properties = [data.get("properties", {}) for data in held]
    names = dict.fromkeys(name for of in properties for name in of)
    return building.finish(
        [(name, column_of([of.get(name, MISSING) for of in properties])) for name in names]
    )


class _Named(View):
    """A view whose nodes are known by the names a networkx graph gives them."""

    def __init__(self, view: compiled.View, names: list[Any]) -> None:
        super().__init__(view)
        self._names = names

    @cached_property
    def ids(self) -> np.ndarray:
        named = np.empty(len(self._names), dtype=object)
        named[:] = self._names
        return named


def view(graph: nx.MultiDiGraph) -> View:
    """All of ``graph``, whose nodes may be anything, as an algorithm is given it."""
    numbered = nx.relabel_nodes(graph, {node: i for i, node in enumerate(graph)})
    return _Named(compiled_graph(numbered).view(None, None), list(graph))


def by_node(graph: View, values: np.ndarray | Sequence[Any]) -> dict[Any, Any]:
    """An algorithm's ``values``, one for each node of ``graph`` in its order, by the node."""
    held = values.tolist() if isinstance(values, np.ndarray) else values
    return dict(zip(graph, held, strict=True))


def scored(values: dict[int, Any]) -> tuple[np.ndarray, Column]:
    """``values`` as ``catalog.mutate`` takes them: the nodes, and the value of each."""
    return _ids(values), column_of([*values.values()])


def nodes_of(graph: compiled.Graph) -> dict[int, dict[str, Any]]:
    """Each node's ``labels`` and ``properties``, by its id."""
    whole = View(graph.view(None, None))
    names = {prop for _label, props in graph.node_schema() for prop, _last in props}
    held = {name: whole.property(name) for name in sorted(names)}
    return {
        node: {
            "labels": whole.labels[at],
            "properties": {n: of[at] for n, of in held.items() if of[at] is not MISSING},
        }
        for at, node in enumerate(whole)
    }


def relationships_of(graph: compiled.Graph) -> list[tuple[int, int, dict[str, Any]]]:
    """Each relationship, in the projection's order: its source, its target, and its ``type``, and
    ``properties`` where it holds one."""
    sources, targets, type_of, properties = graph.relationships()
    held = {name: values_of(Column(*column)) for name, column in properties}
    out = []
    for at, (source, target, kind) in enumerate(
        zip(
            np.frombuffer(sources, dtype=np.int64).tolist(),
            np.frombuffer(targets, dtype=np.int64).tolist(),
            np.frombuffer(type_of, dtype=np.uint32).tolist(),
        )
    ):
        of = {name: values[at] for name, values in held.items() if values[at] is not MISSING}
        out.append(
            (source, target, {"type": graph.types()[kind], **({"properties": of} if of else {})})
        )
    return out
