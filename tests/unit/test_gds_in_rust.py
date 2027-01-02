# Copyright (c) 2026 Kenneth Stott
# Canary: fe17109d-7fbf-40c1-80f6-786698f21749
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2448, GRAPH ALGORITHMS RUN IN RUST: over generated graphs, with parallel, self and no
relationships, each algorithm answers what scipy or networkx does, or what its definition says; a
call that is cancelled or outlives its deadline stops its work; and other threads and the event loop
run on meanwhile."""

# Requirements: REQ-2448

from __future__ import annotations

import asyncio
import itertools
import threading
import time
from collections.abc import Callable

import networkx as nx
import numpy as np
import pytest
from scipy.sparse import csgraph, csr_array

from provisa._encoders import graph as compiled
from provisa.api.errors import ApiError
from provisa.core import request_deadline
from provisa.graph_analytics import algorithms, catalog, modes, paths, relationship_modes
from provisa.graph_analytics.arrays import View, off_the_loop
from tests.unit.gds_graphs import compiled_graph


def _drawn(nodes: int, size: int, seed: int, *, undirected: bool = False) -> compiled.Graph:
    """``size`` relationships between ``nodes`` nodes, some far busier than others, some parallel,
    some from a node to itself; the ids of the nodes are in no order."""
    draw = np.random.default_rng(seed)
    ids = draw.permutation(nodes).astype(np.int64) * 3 - nodes
    building = compiled.Builder()
    building.label(ids, "N")
    sources = ids[(nodes * draw.random(size) ** 2).astype(np.int64)]
    targets = ids[draw.integers(0, nodes, size)]
    building.relate(sources, targets, ["R"], None, "UNDIRECTED" if undirected else "NATURAL")
    return building.finish([])


def _matrix(graph: View) -> csr_array:
    """How many relationships lead from each node to each."""
    starts, to, times = graph.compiled.joined(True)
    shape = (len(graph), len(graph))
    held = [np.frombuffer(part, dtype=np.uint32).astype(np.int32) for part in (to, starts)]
    return csr_array((np.frombuffer(times, dtype=np.float64), *held), shape=shape)


#: Nodes and relationships: none, few (most nodes alone), some, many.
_SIZES = [(0, 0), (1, 3), (50, 0), (300, 120), (300, 420), (300, 3000)]


@pytest.fixture(params=_SIZES, ids=str)
def graph(request) -> View:
    return View(_drawn(*request.param, seed=3).view(None, None) if request.param[0] else _none())


def _none() -> compiled.View:
    return compiled.Builder().finish([]).view(None, None)


@pytest.fixture(params=_SIZES[1:], ids=str)
def both_ways(request) -> View:
    return View(_drawn(*request.param, seed=4, undirected=True).view(None, None))


# --- the answers ---------------------------------------------------------------------------------


@pytest.mark.parametrize("article", [False, True])
def test_page_rank_is_the_sum_of_what_is_sent_step_by_step(graph, article):
    joined = _matrix(graph).toarray()
    out = joined.sum(axis=1)
    shared = out + (out.mean() if article and len(out) else 0.0)
    share = np.divide(1.0, shared, out=np.zeros_like(shared), where=shared > 0)
    scores = change = np.full(len(out), 1 - 0.85)
    for _ in range(19):
        change = 0.85 * (change * share) @ joined
        scores = scores + change
    of = algorithms.article_rank if article else algorithms.page_rank
    found = of(graph, 0.85, 20, 0.0)
    assert found.scores == pytest.approx(scores, rel=1e-12)
    # With no tolerance it ends before the last iteration only where no change is left.
    assert found.did_converge == (found.ran_iterations < 20)


def test_eigenvector_is_the_leading_one():
    graph = View(_drawn(200, 2000, seed=5, undirected=True).view(None, None))
    _values, vectors = np.linalg.eigh(_matrix(graph).toarray())
    found = algorithms.eigenvector(graph, 10_000, 1e-14)
    assert found.did_converge
    assert found.scores == pytest.approx(np.abs(vectors[:, -1]), abs=1e-10)


def test_degrees_are_the_matrixs_sums(graph):
    joined = _matrix(graph)
    out, into = joined.sum(axis=1), joined.sum(axis=0)
    assert graph.degrees("NATURAL").tolist() == out.tolist()
    assert graph.degrees("REVERSE").tolist() == into.tolist()
    assert graph.degrees("UNDIRECTED").tolist() == (out + into).tolist()


@pytest.mark.parametrize("connection", ["weak", "strong"])
def test_components_are_scipys(graph, connection):
    if len(graph):
        _count, theirs = csgraph.connected_components(_matrix(graph), connection=connection)
    else:
        theirs = np.array([], dtype=int)
    # A component is known by its first node, or by its rank among the first nodes.
    first, rank = {}, {}
    for at, of in enumerate(theirs.tolist()):
        first.setdefault(of, at)
        rank.setdefault(of, len(rank))
    search = {
        "weak": algorithms.weakly_connected_components,
        "strong": algorithms.strongly_connected_components,
    }[connection]
    assert search(graph, False).tolist() == [first[of] for of in theirs.tolist()]
    assert search(graph, True).tolist() == [rank[of] for of in theirs.tolist()]


def _distances(graph: View) -> np.ndarray:
    if not len(graph):
        return np.zeros((0, 0))
    return csgraph.dijkstra(_matrix(graph), unweighted=True)


def test_closeness_and_harmonic_add_up_scipys_distances(graph):
    far = _distances(graph)
    reaches = np.isfinite(far) & (far > 0)
    others, total = reaches.sum(axis=0), np.where(reaches, far, 0).sum(axis=0)
    close = np.divide(others, total, out=np.zeros(len(far)), where=total > 0)
    rest = max(len(far) - 1, 1)
    near = np.divide(1.0, far, out=np.zeros_like(far), where=reaches).sum(axis=0)
    assert algorithms.closeness(graph, False) == pytest.approx(close, rel=1e-12)
    assert algorithms.closeness(graph, True) == pytest.approx(close * others / rest, rel=1e-12)
    assert algorithms.harmonic(graph) == pytest.approx(near / rest, rel=1e-12)


def test_every_two_nodes_distance_is_scipys(graph):
    far = _distances(graph)
    found = paths.distances(graph, far.size)
    assert found is not None
    at = {node: i for i, node in enumerate(graph)}
    said = {
        (at[a], at[b]): d
        for a, b, d in zip(
            found.sources.tolist(), found.targets.tolist(), found.distances.tolist(), strict=True
        )
    }
    assert len(said) == len(found.sources)
    reached = zip(*np.nonzero(np.isfinite(far) & (far > 0)))
    assert said == {(a, b): far[a, b] for a, b in reached}
    if said:
        assert paths.distances(graph, len(said) - 1) is None


def test_a_search_visits_what_is_reached_and_a_path_is_a_shortest(graph):
    if not len(graph):
        return
    joined, far = _matrix(graph).toarray(), _distances(graph)
    at = {node: i for i, node in enumerate(graph)}
    source = max(at, key=lambda node: joined[at[node]].sum())
    row = far[at[source]]
    reached = {node for node in graph if np.isfinite(row[at[node]])}

    broad = paths.breadth_first(graph, source, [], -1)
    assert set(broad) == reached and len(broad) == len(reached)
    depths = [row[at[node]] for node in broad]
    assert broad[0] == source and depths == sorted(depths)
    near = paths.breadth_first(graph, source, [], 2)
    assert near == [node for node in broad if row[at[node]] <= 2]
    deep = paths.depth_first(graph, source, [], -1)
    assert deep[0] == source and set(deep) == reached and len(deep) == len(reached)

    found = paths.shortest(graph, source, list(graph))
    assert {path[-1] for path in found} == reached
    for path in found:
        assert path[0] == source and len(path) - 1 == row[at[path[-1]]]
        assert all(joined[at[a], at[b]] for a, b in itertools.pairwise(path))

    tree = paths.spanning_tree(graph, source)
    parents = dict(zip(tree.nodes.tolist(), tree.parents.tolist(), strict=True))
    assert set(parents) == reached and parents.pop(source) == source
    for node, parent in parents.items():
        assert joined[at[parent], at[node]] and row[at[node]] == row[at[parent]] + 1


def test_triangles_and_clustering_are_networkxs(both_ways):
    simple = nx.from_scipy_sparse_array(_matrix(both_ways))
    simple.remove_edges_from(list(nx.selfloop_edges(simple)))
    simple = nx.Graph(simple)
    found = algorithms.triangle_count(both_ways)
    assert dict(enumerate(found.tolist())) == nx.triangles(simple)
    clustering = algorithms.local_clustering_coefficient(both_ways, found)
    theirs = nx.clustering(simple)
    assert dict(enumerate(clustering.tolist())) == pytest.approx(theirs, rel=1e-12)

    most = int(np.median(both_ways.degrees()))
    left_out = np.flatnonzero(both_ways.degrees() > most)
    simple.remove_nodes_from(left_out.tolist())
    kept = nx.triangles(simple)
    expected = [kept.get(at, -1) for at in range(len(both_ways))]
    assert algorithms.triangle_count(both_ways, most).tolist() == expected


@pytest.mark.parametrize("others", [None, 0.5, "text"])
def test_a_triangle_count_is_read_of_the_nodes_chosen(others):
    """What the other nodes of the projection hold under its name, nothing included, is no matter."""
    joined = nx.MultiDiGraph()
    for node in range(3):
        joined.add_node(node, labels=("A",), properties={"count": 1})
    held = {} if others is None else {"count": others}
    joined.add_node(3, labels=("B",), properties=held)
    joined.add_edges_from((a, b) for a, b in itertools.permutations(range(3), 2))
    chosen = View(compiled_graph(joined).view(["A"], None))
    algorithm = modes.local_clustering_coefficient_stream.__self__
    config = {**modes.CONFIG, **algorithm.config, "triangleCountProperty": "count"}
    call = modes.Call("p", chosen, config, True, frozenset({"triangleCountProperty"}))
    assert algorithm.compute(call).values.tolist() == [1.0, 1.0, 1.0]


@pytest.mark.parametrize("seed", range(4))
def test_the_paths_of_apocs_procedures_are_networkxs(seed):
    draw = np.random.default_rng(seed)
    begins, ends = draw.integers(0, 9, (2, 24)).astype(np.uint32)
    costs = draw.integers(1, 6, 24).astype(np.float64)
    theirs = nx.MultiDiGraph()
    theirs.add_nodes_from(range(9))
    for step in range(24):
        theirs.add_edge(int(begins[step]), int(ends[step]), key=step)
    steps = compiled.Steps(9, begins, ends)

    def read(found: tuple[bytearray, bytearray]) -> list[tuple[int, ...]]:
        last = np.frombuffer(found[0], dtype=np.int64).tolist()
        held = np.frombuffer(found[1], dtype=np.uint32).tolist()
        return [tuple(held[a:b]) for a, b in itertools.pairwise([0, *last])]

    for start, end in itertools.permutations(range(4), 2):
        every = {
            tuple(key for _a, _b, key in path)
            for path in nx.all_simple_edge_paths(theirs, start, end)
        }
        found = read(steps.simple(start, end, 9))
        assert set(found) == every and len(found) == len(every)
        assert [*map(len, found)] == sorted(map(len, found))
        assert read(steps.simple(start, end, 3)) == [path for path in found if len(path) <= 3]

        spent, paths_found = steps.cheapest(costs, start, end, 5)
        cheapest = read(paths_found)
        least = sorted(costs[list(path)].sum() for path in every)[:5]
        assert np.frombuffer(spent, dtype=np.float64).tolist() == least
        assert [costs[list(path)].sum() for path in cheapest] == least
        assert set(cheapest) <= every and len(set(cheapest)) == len(cheapest)

    for depth_first in (False, True):
        froms, walked = steps.tree([0], bytes([15] * 9), None, None, depth_first)
        found = read(walked)
        reached = [int(ends[path[-1]]) if path else 0 for path in found]
        assert set(reached) == {0} | nx.descendants(theirs, 0)
        assert len(reached) == len(set(reached)) and not any(froms)
        for path in found:
            assert [int(begins[s]) for s in path] == [0, *(int(ends[s]) for s in path)][:-1]


# --- a call's end, and what runs beside it --------------------------------------------------------


@pytest.fixture(scope="module")
def large() -> compiled.Graph:
    """A graph whose closeness takes far longer than a test waits."""
    return _drawn(400_000, 2_000_000, seed=1)


def _projected(monkeypatch, graph: compiled.Graph) -> None:
    held = catalog.Projection("g", graph, {}, {}, {"R": "NATURAL"})

    async def get(_state, _name):
        return held

    monkeypatch.setattr(catalog, "get", get)


class _Work:
    """An algorithm's compute, and when it began and ended."""

    def __init__(self, compute: Callable) -> None:
        self._compute = compute
        self.began = threading.Event()
        self.ended = threading.Event()
        self.raised: BaseException | None = None

    def __call__(self, call):
        self.began.set()
        try:
            return self._compute(call)
        except BaseException as exc:
            self.raised = exc
            raise
        finally:
            self.ended.set()


@pytest.fixture
def closeness(monkeypatch, large) -> _Work:
    _projected(monkeypatch, large)
    algorithm = modes.closeness_stats.__self__
    work = _Work(algorithm.compute)
    # The algorithm is frozen: its own compute is put back with it.
    monkeypatch.setitem(vars(algorithm), "compute", work)
    return work


_ARGS = {"graphName": "g", "configuration": {}}


async def test_a_call_past_its_deadline_ends_and_its_work_stops(closeness):
    work = closeness
    began = time.monotonic()
    with pytest.raises(TimeoutError):
        with request_deadline.within(0.5):
            await modes.closeness_stats(_ARGS, None, "r")
    assert time.monotonic() - began < 5
    assert await asyncio.to_thread(work.ended.wait, 5)
    assert isinstance(work.raised, RuntimeError) and "stopped" in str(work.raised)


async def test_a_cancelled_call_stops_its_work(closeness):
    work = closeness
    call = asyncio.ensure_future(modes.closeness_stats(_ARGS, None, "r"))
    assert await asyncio.to_thread(work.began.wait, 30)
    call.cancel()
    with pytest.raises(asyncio.CancelledError):
        await call
    assert await asyncio.to_thread(work.ended.wait, 5)
    assert isinstance(work.raised, RuntimeError)


async def test_other_threads_and_the_loop_run_on_while_an_algorithm_does(large):
    """REQ-1900: scipy held the interpreter for a whole call, and a worker that does not answer its
    supervisor meanwhile is killed."""
    graph = View(large.view(None, None))
    beats = {"thread": 0, "loop": 0}
    over = threading.Event()

    def ticking() -> None:
        while not over.wait(0.005):
            beats["thread"] += 1

    thread = threading.Thread(target=ticking)
    thread.start()
    work = asyncio.ensure_future(off_the_loop(lambda: algorithms.closeness(graph, True), graph))
    try:
        for _ in range(100):
            await asyncio.sleep(0.005)
            beats["loop"] += 1
        assert not work.done()  # all of them ran beside it
        assert beats["thread"] >= 25
    finally:
        over.set()
        thread.join()
        work.cancel()
    with pytest.raises(asyncio.CancelledError):
        await work


async def test_more_pairs_than_one_call_answers_are_refused(monkeypatch):
    _projected(monkeypatch, _drawn(200, 2000, seed=2))
    monkeypatch.setattr(relationship_modes, "MOST_PAIRS", 1000)
    with pytest.raises(ApiError) as caught:
        await relationship_modes.all_shortest_paths_stream(_ARGS, None, "r")
    assert (caught.value.status_code, caught.value.code) == (400, "gds.too_many_pairs")
