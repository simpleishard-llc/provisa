# Copyright (c) 2026 Kenneth Stott
# Canary: eaefe51b-63e8-4bde-9e61-f3422f9d8e46
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Which nodes of a projection are alike (REQ-2448): by the nodes they lead to
(``gds.nodeSimilarity``) and by the properties they hold (``gds.knn``).

Neo4j's k-nearest neighbours starts at random and improves its guess; here every two nodes are
compared, so the answer is the one that search approaches and is the same on every worker. Equal
similarities are taken in the projection's order.
"""

# Requirements: REQ-2448

from __future__ import annotations

import heapq
import math
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any

import numpy as np

from provisa.graph_analytics.arrays import View

#: One node, another, and how alike they are.
type Pair = tuple[int, int, float]


# --- by the nodes they lead to ---------------------------------------------------------------------

#: How alike two sets are, from how many they share and how many each holds.
type SetMetric = Callable[[int, int, int], float]


def jaccard(shared: int, left: int, right: int) -> float:
    return shared / (left + right - shared)


def overlap(shared: int, left: int, right: int) -> float:
    return shared / min(left, right)


def cosine(shared: int, left: int, right: int) -> float:
    return shared / math.sqrt(left * right)


def tversky(alpha: float, beta: float) -> SetMetric:
    def metric(shared: int, left: int, right: int) -> float:
        return shared / (shared + alpha * (left - shared) + beta * (right - shared))

    return metric


@dataclass(frozen=True)
class Limits:
    """How many pairs are kept: ``per_node`` for each node and ``in_all`` (0: every one), the most
    alike first, or the least where ``bottom``."""

    per_node: int
    in_all: int
    per_node_bottom: bool = False
    in_all_bottom: bool = False


def _best(pairs: Iterable[Pair], count: int, bottom: bool) -> list[Pair]:
    # Each stands in the projection's order, which a tie keeps.
    if bottom:
        return heapq.nsmallest(count, pairs, key=lambda p: p[2])
    return heapq.nlargest(count, pairs, key=lambda p: p[2])


def node_similarity(
    graph: View,
    metric: SetMetric,
    cutoff: float,
    degrees: tuple[int, int],
    limits: Limits,
) -> tuple[int, list[Pair]]:
    """How many nodes were compared (those leading to at least and at most ``degrees`` others),
    and the pairs of them at least ``cutoff`` alike, within ``limits``."""
    least, most = degrees
    leads = {
        node: set(found) for node, found in graph.led_to().items() if least <= len(found) <= most
    }
    led_from: dict[int, list[int]] = defaultdict(list)
    for node, found in leads.items():
        for target in found:
            led_from[target].append(node)
    at = {node: i for i, node in enumerate(leads)}

    def of(node: int) -> list[Pair]:
        shared = Counter(other for target in leads[node] for other in led_from[target])
        del shared[node]
        alike = (
            (node, other, metric(shared[other], len(leads[node]), len(leads[other])))
            for other in sorted(shared, key=at.__getitem__)
        )
        return _best((p for p in alike if p[2] >= cutoff), limits.per_node, limits.per_node_bottom)

    pairs = [pair for node in leads if leads[node] for pair in of(node)]
    if limits.in_all:
        pairs = _best(pairs, limits.in_all, limits.in_all_bottom)
    return len(leads), pairs


# --- by the properties they hold -------------------------------------------------------------------

#: How alike the node at a position is to every node, by position.
type Row = Callable[[int], np.ndarray]


def _scalar(values: list[Any]) -> Row:
    held = np.array(values, dtype=float)
    return lambda i: 1.0 / (1.0 + np.abs(held - held[i]))


def _of_sets(metric: Callable[[np.ndarray, int, np.ndarray], np.ndarray]) -> Any:
    """A metric of lists of whole numbers, from how many two share and how many each holds: a
    number a list holds twice is shared as often as both hold it."""

    def row_of(values: list[list[int]]) -> Row:
        counts = [Counter(v) for v in values]
        sizes = np.array([len(v) for v in values], dtype=float)
        holding: dict[int, list[tuple[int, int]]] = defaultdict(list)
        for i, count in enumerate(counts):
            for number, times in count.items():
                holding[number].append((i, times))

        def row(i: int) -> np.ndarray:
            shared = np.zeros(len(values))
            for number, times in counts[i].items():
                for other, others in holding[number]:
                    shared[other] += min(times, others)
            return metric(shared, len(values[i]), sizes)

        return row

    return row_of


def _divided(above: np.ndarray, below: np.ndarray) -> np.ndarray:
    """``above`` over ``below``, 0 where that is no number, as Neo4j answers it."""
    return np.divide(above, below, out=np.zeros_like(above), where=below != 0)


def _cosine_row(held: np.ndarray) -> Row:
    lengths = np.sqrt((held * held).sum(axis=1))

    def row(i: int) -> np.ndarray:
        below = lengths * lengths[i]
        return np.where(below != 0, (_divided(held @ held[i], below) + 1.0) / 2.0, 0.0)

    return row


def _euclidean_row(held: np.ndarray) -> Row:
    return lambda i: 1.0 / (1.0 + np.sqrt(((held - held[i]) ** 2).sum(axis=1)))


def _pearson_row(held: np.ndarray) -> Row:
    return _cosine_row(held - held.mean(axis=1, keepdims=True))


#: The metrics of a list of whole numbers and of a list of floats, the default of each first.
WHOLE_METRICS: dict[str, Callable[[list[list[int]]], Row]] = {
    "JACCARD": _of_sets(lambda shared, left, right: _divided(shared, left + right - shared)),
    "OVERLAP": _of_sets(lambda shared, left, right: _divided(shared, np.minimum(left, right))),
}
FLOAT_METRICS: dict[str, Callable[[np.ndarray], Row]] = {
    "COSINE": _cosine_row,
    "EUCLIDEAN": _euclidean_row,
    "PEARSON": _pearson_row,
}


class NoMetric(ValueError):
    """A property's values have no metric, or not the one asked for: ``takes`` says which."""

    def __init__(self, takes: str) -> None:
        super().__init__(takes)
        self.takes = takes


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def row_of(values: list[Any], metric: str) -> Row:
    """How alike nodes holding ``values`` are by ``metric`` (``DEFAULT``: their type's own)."""
    if all(_is_number(v) for v in values):
        if metric != "DEFAULT":
            raise NoMetric("numbers, which are compared by their difference: name no metric")
        return _scalar(values)
    if not all(isinstance(v, list) and all(_is_number(x) for x in v) for v in values):
        raise NoMetric("numbers in some nodes and not in others, or values that are no numbers")
    whole = all(isinstance(x, int) for v in values for x in v)
    held: Any = WHOLE_METRICS if whole else FLOAT_METRICS
    what = "lists of whole numbers" if whole else "lists of floats"
    named = next(iter(held)) if metric == "DEFAULT" else metric
    if named not in held:
        raise NoMetric(f"{what}, compared by one of {', '.join(held)}")
    if whole:
        return held[named](values)
    if len({len(v) for v in values}) > 1:
        raise NoMetric("lists of floats of different lengths")
    return held[named](np.array(values, dtype=float))


def nearest(nodes: list[int], rows: list[Row], top: int, cutoff: float) -> list[Pair]:
    """For each of ``nodes``, the ``top`` most alike to it, at least ``cutoff`` alike; where
    several properties are compared, alike is the mean of them."""
    out: list[Pair] = []
    for i, node in enumerate(nodes):
        alike = np.mean([row(i) for row in rows], axis=0)
        alike[i] = -1.0  # no node is its own neighbour
        order = np.argsort(-alike, kind="stable")[:top]
        out += [(node, nodes[j], float(alike[j])) for j in order if j != i and alike[j] >= cutoff]
    return out
