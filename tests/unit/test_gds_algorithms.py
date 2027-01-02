# Copyright (c) 2026 Kenneth Stott
# Canary: a24b4422-eedf-4a21-a012-43333ef349da
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2448: PageRank answers the scores Neo4j documents, and weakly connected components what
networkx answers, on graphs with dangling nodes, parallel relationships and several components."""

# Requirements: REQ-2448

from __future__ import annotations

import networkx as nx
import pytest

from provisa.graph_analytics import algorithms
from tests.unit.gds_graphs import by_node, view


def _fixture() -> nx.MultiDiGraph:
    """A directed graph of two components, a dangling node and a parallel relationship."""
    g = nx.MultiDiGraph(nx.gnp_random_graph(40, 0.08, seed=7, directed=True))
    g.add_edges_from([(1, 2), (1, 2), (40, 41), (41, 42)])  # 42 is dangling
    return nx.relabel_nodes(g, {n: f"N|{n}" for n in g})


def _documented() -> nx.MultiDiGraph:
    """The example graph of Neo4j's PageRank page
    (neo4j.com/docs/graph-data-science/current/algorithms/page-rank)."""
    pages = ("About", "Product", "Links")
    sites = ("Site A", "Site B", "Site C", "Site D")
    return nx.MultiDiGraph(
        [("Home", p) for p in pages]
        + [(p, "Home") for p in pages]
        + [("Links", s) for s in sites]
        + [(s, "Home") for s in sites]
    )


def _page_rank(graph: nx.MultiDiGraph, *config) -> tuple[algorithms.Ranked, dict]:
    held = view(graph)
    ranked = algorithms.page_rank(held, *config)
    return ranked, by_node(held, ranked.scores)


def test_page_rank_answers_the_scores_neo4j_documents():
    ranked, scores = _page_rank(_documented(), 0.85, 20, 1e-7)
    assert ranked.ran_iterations == 20
    assert scores == pytest.approx(
        {
            "Home": 3.215681999884452,
            **dict.fromkeys(("About", "Links", "Product"), 1.0542700552146722),
            **dict.fromkeys(("Site A", "Site B", "Site C", "Site D"), 0.3278578964488539),
        },
        abs=1e-12,
    )


def test_page_rank_answers_the_scores_neo4j_documents_for_a_tolerance():
    """A change no greater than the tolerance is passed on to no other node."""
    ranked, scores = _page_rank(_documented(), 0.85, 20, 0.1)
    assert ranked.did_converge
    assert scores == pytest.approx(
        {
            "Home": 1.5812450669583336,
            **dict.fromkeys(("About", "Links", "Product"), 0.5980194356381945),
            **dict.fromkeys(("Site A", "Site B", "Site C", "Site D"), 0.23374955154166668),
        },
        abs=1e-12,
    )


@pytest.mark.parametrize("damping", [0.85, 0.5])
def test_page_rank_with_no_dangling_node_is_networkxs_times_the_node_count(damping):
    graph = _documented()
    ranked, scores = _page_rank(graph, damping, 1000, 1e-12)
    expected = nx.pagerank(nx.DiGraph(graph), alpha=damping, max_iter=1000, tol=1e-13)
    assert ranked.did_converge and 1 <= ranked.ran_iterations < 1000
    assert scores == pytest.approx({n: s * len(graph) for n, s in expected.items()})


def test_a_dangling_node_passes_its_score_to_none_and_each_relationship_counts():
    graph = nx.MultiDiGraph([("a", "b"), ("a", "b"), ("a", "c")])
    ranked, scores = _page_rank(graph, 0.85, 100, 1e-9)
    assert ranked.did_converge
    assert scores == pytest.approx(
        {"a": 0.15, "b": 0.15 + 0.85 * 0.15 * 2 / 3, "c": 0.15 + 0.85 * 0.15 / 3}
    )


def test_page_rank_that_does_not_converge_answers_its_scores_so_far():
    ranked, scores = _page_rank(_fixture(), 0.85, 2, 1e-12)
    assert (ranked.did_converge, ranked.ran_iterations) == (False, 2)
    assert min(scores.values()) == pytest.approx(0.15)


def test_page_rank_of_an_empty_graph():
    ranked, scores = _page_rank(nx.MultiDiGraph(), 0.85, 20, 1e-7)
    assert (scores, ranked.ran_iterations, ranked.did_converge) == ({}, 0, True)


@pytest.mark.parametrize("consecutive", [False, True])
def test_wcc_matches_networkx(consecutive):
    graph = _fixture()
    held = view(graph)
    components = by_node(held, algorithms.weakly_connected_components(held, consecutive))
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
