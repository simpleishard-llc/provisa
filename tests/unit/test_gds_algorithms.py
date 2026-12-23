# Copyright (c) 2026 Kenneth Stott
# Canary: a24b4422-eedf-4a21-a012-43333ef349da
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2448: PageRank and weakly connected components answer what networkx answers, on graphs
with dangling nodes, parallel relationships and several components."""

# Requirements: REQ-2448

from __future__ import annotations

import networkx as nx
import pytest

from provisa.graph_analytics import algorithms


def _fixture() -> nx.MultiDiGraph:
    """A directed graph of two components, a dangling node and a parallel relationship."""
    g = nx.MultiDiGraph(nx.gnp_random_graph(40, 0.08, seed=7, directed=True))
    g.add_edges_from([(1, 2), (1, 2), (40, 41), (41, 42)])  # 42 is dangling
    return nx.relabel_nodes(g, {n: f"N|{n}" for n in g})


@pytest.mark.parametrize("damping", [0.85, 0.5])
def test_page_rank_matches_networkx(damping):
    graph = _fixture()
    ranked = algorithms.page_rank(graph, damping, 100, 1e-8)
    expected = nx.pagerank(graph, alpha=damping, max_iter=100, tol=1e-8)
    assert ranked.did_converge and 1 <= ranked.ran_iterations < 100
    assert ranked.scores.keys() == expected.keys()
    for node, score in expected.items():
        assert ranked.scores[node] == pytest.approx(score, abs=1e-12)


def test_page_rank_that_does_not_converge_answers_its_scores_so_far():
    graph = _fixture()
    ranked = algorithms.page_rank(graph, 0.85, 2, 1e-12)
    with pytest.raises(nx.PowerIterationFailedConvergence):
        nx.pagerank(graph, max_iter=2, tol=1e-12)
    assert (ranked.did_converge, ranked.ran_iterations) == (False, 2)
    assert sum(ranked.scores.values()) == pytest.approx(1.0)


def test_page_rank_of_an_empty_graph():
    assert algorithms.page_rank(nx.MultiDiGraph(), 0.85, 20, 1e-7).scores == {}


@pytest.mark.parametrize("consecutive", [False, True])
def test_wcc_matches_networkx(consecutive):
    graph = _fixture()
    components = algorithms.weakly_connected_components(graph, consecutive)
    got: dict[int, set[str]] = {}
    for node, component in components.items():
        got.setdefault(component, set()).add(node)
    expected = list(nx.weakly_connected_components(graph))
    assert sorted(map(sorted, got.values())) == sorted(map(sorted, expected))
    if consecutive:
        assert set(got) == set(range(len(expected)))


def test_distribution_keys_as_neo4j():
    out = algorithms.distribution([1.0, 2.0, 3.0, 4.0], algorithms.CENTRALITY_PERCENTILES)
    assert out == {
        "min": 1.0,
        "max": 4.0,
        "mean": 2.5,
        "p50": 2.0,
        "p75": 3.0,
        "p90": 4.0,
        "p95": 4.0,
        "p99": 4.0,
        "p999": 4.0,
    }
