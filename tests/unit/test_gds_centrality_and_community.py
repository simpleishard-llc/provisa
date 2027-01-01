# Copyright (c) 2026 Kenneth Stott
# Canary: e3c9900a-267d-419b-a473-50a6a484f68a
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2448: centrality and community, each called over Cypher in its stream, stats and mutate modes.

The graphs and the answers are the published examples of the Neo4j Graph Data Science manual
(neo4j.com/docs/graph-data-science/current/algorithms/<algorithm>), or worked out by hand where the
manual has none. A community's id is Neo4j's own number for a node of it, so communities are
compared by the nodes they hold.
"""

# Requirements: REQ-2448

from __future__ import annotations

import networkx as nx
import pytest

from provisa.api.errors import ApiError
from provisa.graph_analytics import algorithms, catalog, communities
from provisa.graph_analytics.arrays import View
from provisa.graph_analytics.catalog import Projection
from tests.unit.gds_graphs import compiled_graph, nodes_of, view
from tests.unit.test_gds_procedures import (  # noqa: F401
    _call,
    _known,
    cypher,
    reads,
    session_of,
    state,
)

_loop = pytest.mark.asyncio(loop_scope="session")

_WEB = [
    ("Home", "About"),
    ("Home", "Links"),
    ("Home", "Product"),
    ("About", "Home"),
    ("Product", "Home"),
    ("Site A", "Home"),
    ("Site B", "Home"),
    ("Site C", "Home"),
    ("Site D", "Home"),
    ("Links", "Home"),
    ("Links", "Site A"),
    ("Links", "Site B"),
    ("Links", "Site C"),
    ("Links", "Site D"),
]
_FOLLOWS = [
    ("Alice", "Carol"),
    ("Bob", "Carol"),
    ("Carol", "Dan"),
    ("Carol", "Eve"),
    ("Dan", "Frank"),
    ("Eve", "Frank"),
    ("Frank", "Gale"),
]
_LINE = [p for a, b in zip("ABCD", "BCDE") for p in ((a, b), (b, a))]
_HARMONIC = [("Alice", "Bob"), ("Bob", "Charles"), ("Doug", "Ethan")]
#: The degree example, projected with each relationship reversed.
_FOLLOWERS = [
    ("Doug", "Alice"),
    ("Bridget", "Alice"),
    ("Charles", "Alice"),
    ("Doug", "Mark"),
    ("Michael", "Mark"),
    ("Doug", "Bridget"),
    ("Doug", "Charles"),
    ("Doug", "Michael"),
]
_SCC = [
    ("Alice", "Bridget"),
    ("Alice", "Charles"),
    ("Mark", "Doug"),
    ("Mark", "Michael"),
    ("Bridget", "Michael"),
    ("Doug", "Mark"),
    ("Michael", "Alice"),
    ("Alice", "Michael"),
    ("Bridget", "Alice"),
    ("Michael", "Bridget"),
]
#: The label propagation example, in the order that gives its published labels (1 and 5).
_LABELLED = [
    ("Alice", "Michael"),
    ("Alice", "Charles"),
    ("Alice", "Bridget"),
    ("Charles", "Doug"),
    ("Doug", "Mark"),
    ("Mark", "Doug"),
    ("Bridget", "Alice"),
    ("Bridget", "Michael"),
    ("Michael", "Alice"),
    ("Michael", "Bridget"),
]
_TWO_CLUSTERS = [
    ("Alice", "Bridget"),
    ("Alice", "Charles"),
    ("Charles", "Bridget"),
    ("Alice", "Doug"),
    ("Mark", "Doug"),
    ("Mark", "Michael"),
    ("Michael", "Mark"),
]
_LEVELS = [
    (a, b)
    for a, b in "ab ad af bd bx bg be cx cf dk ex ef eh fg gh hi hj ik jk jm jn km kl ln mn".split()
]
_KNOWS = [
    ("Michael", "Karin"),
    ("Michael", "Chris"),
    ("Will", "Michael"),
    ("Mark", "Michael"),
    ("Mark", "Will"),
    ("Alice", "Michael"),
    ("Will", "Chris"),
    ("Chris", "Karin"),
]
_FRIENDS = [
    ("Alice", "Bridget"),
    ("Bridget", "Charles"),
    ("Charles", "Doug"),
    ("Charles", "Harry"),
    ("Doug", "Eli"),
    ("Doug", "Filip"),
    ("Doug", "Greg"),
    ("Eli", "Filip"),
    ("Eli", "Greg"),
    ("Filip", "Greg"),
    ("Greg", "Harry"),
    ("Ian", "James"),
]


def _graph(relationships, *, undirected: bool = False, nodes=()) -> nx.MultiDiGraph:
    """The relationships over nodes named as the manual names them, held as a projection does."""
    graph = nx.MultiDiGraph()
    for name in dict.fromkeys([*nodes, *(end for r in relationships for end in r)]):
        graph.add_node(name, labels=("Node",), properties={})
    for source, target in relationships:
        graph.add_edge(source, target, type="LINK")
        if undirected:
            graph.add_edge(target, source, type="LINK")
    return graph


def _view(relationships, **as_held) -> View:
    """:func:`_graph`, as an algorithm is given it."""
    return view(_graph(relationships, **as_held))


class _Held:
    """A graph held as projection ``g`` of the caller, and calls of an algorithm over it."""

    def __init__(self, state, graph: nx.MultiDiGraph, undirected: bool) -> None:  # noqa: F811
        self._state = state
        self._names = dict(enumerate(graph, start=100))
        self._undirected = undirected
        self._graph = nx.relabel_nodes(graph, {name: i for i, name in self._names.items()})

    async def add(self) -> _Held:
        await catalog.add(
            self._state,
            Projection(
                name="g",
                graph=compiled_graph(self._graph),
                projected={"nodeProjection": {}, "relationshipProjection": {}},
                configuration={},
                orientations={"LINK": "UNDIRECTED" if self._undirected else "NATURAL"},
            ),
        )
        return self

    async def rows(self, procedure: str, config: str = "{}") -> list[dict]:
        return await _call(self._state, "analyst", f"CALL gds.{procedure}('g', {config})")

    async def stream(self, algorithm: str, column: str, config: str = "{}") -> dict:
        rows = await self.rows(f"{algorithm}.stream", config)
        assert set(rows[0]) >= {"nodeId", column}
        return {self._names[r["nodeId"]]: r[column] for r in rows}

    async def one(self, procedure: str, config: str = "{}") -> dict:
        (row,) = await self.rows(procedure, config)
        return row

    async def property(self, name: str) -> dict:
        held = await catalog.get(self._state, "g")
        return {self._names[n]: of["properties"][name] for n, of in nodes_of(held.graph).items()}

    async def listed(self) -> dict:
        (row,) = await _call(self._state, "analyst", "CALL gds.graph.list('g')")
        return row


@pytest.fixture
def holds(state, session_of):  # noqa: F811
    async def held(relationships, *, undirected: bool = False, nodes=()) -> _Held:
        graph = _graph(relationships, undirected=undirected, nodes=nodes)
        return await _Held(state, graph, undirected).add()

    with session_of():
        yield held


def _groups(ids: dict) -> list[str]:
    """The names each id is given to, sorted."""
    out: dict[int, list[str]] = {}
    for name, held in ids.items():
        out.setdefault(held, []).append(name)
    return sorted(" ".join(sorted(names)) for names in out.values())


_MILLIS = {"preProcessingMillis", "computeMillis", "postProcessingMillis"}
_CENTRALITY = {"centralityDistribution", "configuration"}
_RUN = {"ranIterations", "didConverge"}
_COMMUNITY = {"communityCount", "communityDistribution", "configuration"}
_LEVELLED = {*_COMMUNITY, "ranLevels", "modularity", "modularities"}

#: Each algorithm, a graph it runs over, the columns of its stream and those of its stats beside the
#: timings; a mutate answers these, mutateMillis and nodePropertiesWritten.
_ALGORITHMS = {
    "pageRank": (_WEB, False, {"score"}, _CENTRALITY | _RUN),
    "articleRank": (_WEB, False, {"score"}, _CENTRALITY | _RUN),
    "eigenvector": (_WEB, False, {"score"}, _CENTRALITY | _RUN),
    "betweenness": (_FOLLOWS, False, {"score"}, _CENTRALITY),
    "closeness": (_LINE, False, {"score"}, _CENTRALITY),
    "closeness.harmonic": (_HARMONIC, True, {"score"}, _CENTRALITY),
    "degree": (_FOLLOWERS, False, {"score"}, _CENTRALITY),
    "wcc": (
        _HARMONIC,
        False,
        {"componentId"},
        {"componentCount", "componentDistribution", "configuration"},
    ),
    "scc": (
        _SCC,
        False,
        {"componentId"},
        {"componentCount", "componentDistribution", "configuration"},
    ),
    "labelPropagation": (_LABELLED, False, {"communityId"}, _COMMUNITY | _RUN),
    "louvain": (_TWO_CLUSTERS, True, {"communityId", "intermediateCommunityIds"}, _LEVELLED),
    "leiden": (
        _TWO_CLUSTERS,
        True,
        {"communityId", "intermediateCommunityIds"},
        _LEVELLED | {"nodeCount", "didConverge"},
    ),
    "triangleCount": (
        _KNOWS,
        True,
        {"triangleCount"},
        {"globalTriangleCount", "nodeCount", "configuration"},
    ),
    "localClusteringCoefficient": (
        _KNOWS,
        True,
        {"localClusteringCoefficient"},
        {"averageClusteringCoefficient", "nodeCount", "configuration"},
    ),
    "kcore": (_FRIENDS, True, {"coreValue"}, {"degeneracy", "configuration"}),
}


@_loop
class TestEveryAlgorithm:
    @pytest.mark.parametrize("algorithm", _ALGORITHMS)
    async def test_its_three_modes_answer_neo4js_columns(self, holds, algorithm):
        relationships, undirected, streamed, summed = _ALGORITHMS[algorithm]
        held = await holds(relationships, undirected=undirected)
        stream = await held.rows(f"{algorithm}.stream")
        assert set(stream[0]) == {"nodeId", *streamed}
        stats = await held.one(f"{algorithm}.stats")
        assert set(stats) == summed | _MILLIS
        mutate = await held.one(f"{algorithm}.mutate", "{mutateProperty: 'found'}")
        # The manual's harmonic mutate alone answers no postProcessingMillis.
        millis = _MILLIS - (
            {"postProcessingMillis"} if algorithm == "closeness.harmonic" else set()
        )
        assert set(mutate) == summed | millis | {"mutateMillis", "nodePropertiesWritten"}
        assert mutate["nodePropertiesWritten"] == len(stream)
        for column in summed - {"configuration"}:
            assert mutate[column] == stats[column]
        (value,) = streamed - {"intermediateCommunityIds"}
        assert await held.property("found") == await held.stream(algorithm, value)

    @pytest.mark.parametrize("algorithm", _ALGORITHMS)
    async def test_a_key_it_does_not_have_is_refused(self, holds, algorithm):
        held = await holds(*_ALGORITHMS[algorithm][:1], undirected=True)
        with pytest.raises(ApiError) as caught:
            await held.rows(f"{algorithm}.stats", "{noSuchKey: 1}")
        assert caught.value.code == "gds.unexpected_configuration_key"

    @pytest.mark.parametrize(
        ("algorithm", "key"),
        [
            *((a, "relationshipWeightProperty") for a in ("articleRank", "eigenvector")),
            *((a, "relationshipWeightProperty") for a in ("betweenness", "degree")),
            *((a, "relationshipWeightProperty") for a in ("louvain", "leiden", "labelPropagation")),
            *((a, "seedProperty") for a in ("louvain", "leiden", "labelPropagation")),
            ("labelPropagation", "nodeWeightProperty"),
        ],
    )
    async def test_a_property_a_projection_does_not_hold_is_refused(self, holds, algorithm, key):
        held = await holds(_TWO_CLUSTERS, undirected=True)
        with pytest.raises(ApiError) as caught:
            await held.rows(f"{algorithm}.stream", f"{{{key}: 'weight'}}")
        assert caught.value.code == "gds.not_projected"

    @pytest.mark.parametrize("algorithm", ["articleRank", "eigenvector"])
    @pytest.mark.parametrize(
        ("config", "code"),
        [("{sourceNodes: [100]}", "gds.source_nodes"), ("{scaler: 'MinMax'}", "gds.scaler")],
    )
    async def test_personalised_and_scaled_ranks_are_refused(self, holds, algorithm, config, code):
        held = await holds(_WEB)
        with pytest.raises(ApiError) as caught:
            await held.rows(f"{algorithm}.stream", config)
        assert caught.value.code == code

    @pytest.mark.parametrize(
        "algorithm", ["leiden", "triangleCount", "localClusteringCoefficient", "kcore"]
    )
    async def test_one_that_neo4j_runs_on_undirected_graphs_alone_refuses_another(
        self, holds, algorithm
    ):
        held = await holds(_KNOWS)
        with pytest.raises(ApiError) as caught:
            await held.rows(f"{algorithm}.stream")
        assert caught.value.code == "gds.undirected_only"
        assert "'LINK'" in str(caught.value)

    @pytest.mark.parametrize(
        ("algorithm", "config"),
        [
            ("articleRank", "{dampingFactor: 1}"),
            ("eigenvector", "{maxIterations: 0}"),
            ("betweenness", "{samplingSize: 0}"),
            ("degree", "{orientation: 'SIDEWAYS'}"),
            ("louvain", "{maxLevels: 0}"),
            ("leiden", "{gamma: -1}"),
            ("labelPropagation", "{minCommunitySize: 'two'}"),
            ("triangleCount", "{labelFilter: ['Nobody']}"),
            ("localClusteringCoefficient", "{triangleCountProperty: 'absent'}"),
        ],
    )
    async def test_a_value_out_of_range_is_refused_by_its_key(self, holds, algorithm, config):
        held = await holds(_KNOWS, undirected=True)
        with pytest.raises(ApiError) as caught:
            await held.rows(f"{algorithm}.stream", config)
        assert caught.value.code == "gds.configuration_value"
        assert config[1:].split(":")[0] in str(caught.value)


@_loop
class TestCentrality:
    async def test_article_rank(self, holds):
        held = await holds(_WEB)
        assert await held.stream("articleRank", "score") == pytest.approx(
            {
                "Home": 0.5607071761939444,
                **dict.fromkeys(("About", "Links", "Product"), 0.250337073634706),
                **dict.fromkeys(("Site A", "Site B", "Site C", "Site D"), 0.18152391630760797),
            },
            abs=1e-15,
        )
        stats = await held.one("articleRank.stats")
        assert (stats["ranIterations"], stats["didConverge"]) == (19, True)
        assert await held.stream("articleRank", "score", "{tolerance: 0.1}") == pytest.approx(
            {
                "Home": 0.4470707071,
                **dict.fromkeys(("About", "Links", "Product"), 0.2300021265),
                **dict.fromkeys(("Site A", "Site B", "Site C", "Site D"), 0.1688888889),
            },
            abs=1e-10,
        )

    async def test_eigenvector(self, holds):
        held = await holds(_WEB)
        assert await held.stream("eigenvector", "score") == pytest.approx(
            {
                "Home": 0.7465574981728249,
                **dict.fromkeys(("About", "Links", "Product"), 0.33997520529777137),
                **dict.fromkeys(("Site A", "Site B", "Site C", "Site D"), 0.15484062876886298),
            },
            abs=1e-14,
        )
        assert (await held.one("eigenvector.stats"))["ranIterations"] == 20
        assert await held.stream("eigenvector", "score", "{tolerance: 0.1}") == pytest.approx(
            {
                "Home": 0.7108273818583551,
                **dict.fromkeys(("About", "Links", "Product"), 0.3719400001993262),
                **dict.fromkeys(("Site A", "Site B", "Site C", "Site D"), 0.14116155811301126),
            },
            abs=1e-14,
        )
        assert (await held.one("eigenvector.stats", "{tolerance: 0.1}"))["ranIterations"] == 3

    async def test_betweenness(self, holds):
        held = await holds(_FOLLOWS)
        assert await held.stream("betweenness", "score") == {
            "Alice": 0.0,
            "Bob": 0.0,
            "Carol": 8.0,
            "Dan": 3.0,
            "Eve": 3.0,
            "Frank": 5.0,
            "Gale": 0.0,
        }

    async def test_betweenness_of_an_undirected_projection(self, holds):
        held = await holds(_FOLLOWS, undirected=True)
        assert await held.stream("betweenness", "score") == {
            "Alice": 0.0,
            "Bob": 0.0,
            "Carol": 9.5,
            "Dan": 3.0,
            "Eve": 3.0,
            "Frank": 5.5,
            "Gale": 0.0,
        }

    async def test_sampled_betweenness_adds_the_paths_of_the_nodes_drawn(self, holds):
        held = await holds(_FOLLOWS)
        config = "{samplingSize: 2, samplingSeed: 4}"
        drawn = await held.stream("betweenness", "score", config)
        assert drawn == await held.stream("betweenness", "score", config)
        # By hand: what the shortest paths from each node alone add. Gale, with no outgoing
        # relationship, is never drawn before the others.
        carols = {"Carol": 4, "Dan": 1, "Eve": 1, "Frank": 1}
        alone = [
            carols,
            carols,
            {"Dan": 1, "Eve": 1, "Frank": 1},
            {"Frank": 1},
            {"Frank": 1},
            {},
        ]
        pairs = [
            {n: float(a.get(n, 0) + b.get(n, 0)) for n in drawn}
            for i, a in enumerate(alone)
            for b in alone[i + 1 :]
        ]
        assert drawn in pairs
        every = await held.stream("betweenness", "score", "{samplingSize: 7}")
        assert every == await held.stream("betweenness", "score")

    async def test_closeness(self, holds):
        held = await holds(_LINE)
        assert await held.stream("closeness", "score") == pytest.approx(
            {"A": 0.4, "B": 0.5714285714285714, "C": 2 / 3, "D": 0.5714285714285714, "E": 0.4}
        )

    async def test_closeness_and_harmonic_read_the_distances_to_a_node(self, holds):
        # By hand, over a -> b -> c with d apart: a reaches b in 1 and c in 2, b reaches c in 1.
        held = await holds([("a", "b"), ("b", "c")], nodes="abcd")
        assert await held.stream("closeness", "score") == pytest.approx(
            {"a": 0, "b": 1, "c": 2 / 3, "d": 0}
        )
        # Wasserman and Faust: times the nodes that reach it over the 3 others.
        assert await held.stream(
            "closeness", "score", "{useWassermanFaust: true}"
        ) == pytest.approx({"a": 0, "b": 1 / 3, "c": 4 / 9, "d": 0})
        assert await held.stream("closeness.harmonic", "score") == pytest.approx(
            {"a": 0, "b": 1 / 3, "c": 1.5 / 3, "d": 0}
        )

    async def test_harmonic(self, holds):
        held = await holds(_HARMONIC, undirected=True)
        assert await held.stream("closeness.harmonic", "score") == {
            "Alice": 0.375,
            "Bob": 0.5,
            "Charles": 0.375,
            "Doug": 0.25,
            "Ethan": 0.25,
        }

    async def test_degree(self, holds):
        held = await holds(_FOLLOWERS)
        followers = {"Doug": 5, "Michael": 1, "Charles": 1, "Bridget": 1, "Mark": 0, "Alice": 0}
        followees = {"Doug": 0, "Michael": 1, "Charles": 1, "Bridget": 1, "Mark": 2, "Alice": 3}
        assert await held.stream("degree", "score") == followers
        assert await held.stream("degree", "score", "{orientation: 'REVERSE'}") == followees
        assert await held.stream("degree", "score", "{orientation: 'UNDIRECTED'}") == {
            n: followers[n] + followees[n] for n in followers
        }


@_loop
class TestCommunity:
    async def test_louvain(self, holds):
        held = await holds(_TWO_CLUSTERS, undirected=True)
        found = await held.stream("louvain", "communityId")
        assert _groups(found) == ["Alice Bridget Charles", "Doug Mark Michael"]
        stats = await held.one("louvain.stats")
        assert (stats["communityCount"], stats["ranLevels"]) == (2, 1)
        assert stats["modularity"] == pytest.approx(0.3571428571428571)
        assert stats["modularities"] == [stats["modularity"]]

    async def test_louvain_answers_the_communities_of_each_level(self, holds):
        held = await holds(_LEVELS, undirected=True, nodes="abcdefghijklmnx")
        config = "{includeIntermediateCommunities: true}"
        levels = await held.stream("louvain", "intermediateCommunityIds", config)
        first = {n: ids[0] for n, ids in levels.items()}
        last = {n: ids[-1] for n, ids in levels.items()}
        assert _groups(first) == ["a b d", "c e f x", "g h i", "j k l m n"]
        assert _groups(last) == ["a b c d e f x", "g h i", "j k l m n"]
        assert last == await held.stream("louvain", "communityId")
        plain = await held.stream("louvain", "intermediateCommunityIds")
        assert set(plain.values()) == {None}
        await held.one(
            "louvain.mutate", "{mutateProperty: 'levels', includeIntermediateCommunities: true}"
        )
        assert await held.property("levels") == levels
        assert (await held.listed())["schema"]["nodes"]["Node"] == {"levels": "List of Integer"}

    async def test_louvain_stops_at_max_levels(self, holds):
        held = await holds(_LEVELS, undirected=True, nodes="abcdefghijklmnx")
        assert (await held.one("louvain.stats", "{maxLevels: 1}"))["communityCount"] == 4

    async def test_louvain_refuses_consecutive_ids_with_intermediate_communities(self, holds):
        held = await holds(_TWO_CLUSTERS, undirected=True)
        with pytest.raises(ApiError) as caught:
            await held.rows(
                "louvain.stream", "{consecutiveIds: true, includeIntermediateCommunities: true}"
            )
        assert caught.value.code == "gds.consecutive_intermediate"

    async def test_leiden(self, holds):
        held = await holds(_TWO_CLUSTERS, undirected=True)
        found = await held.stream("leiden", "communityId", "{randomSeed: 19}")
        assert _groups(found) == ["Alice Bridget Charles", "Doug Mark Michael"]
        stats = await held.one("leiden.stats", "{randomSeed: 19}")
        assert (stats["communityCount"], stats["nodeCount"], stats["didConverge"]) == (2, 6, True)

    async def test_a_higher_gamma_answers_more_communities(self, holds):
        held = await holds(_LEVELS, undirected=True)
        few = await held.one("leiden.stats", "{gamma: 0.1}")
        many = await held.one("leiden.stats", "{gamma: 5.0}")
        assert few["communityCount"] < many["communityCount"]

    async def test_label_propagation(self, holds):
        held = await holds(_LABELLED)
        found = await held.stream("labelPropagation", "communityId")
        assert found == {"Alice": 1, "Bridget": 1, "Michael": 1, "Charles": 5, "Doug": 5, "Mark": 5}
        stats = await held.one("labelPropagation.stats")
        assert (stats["communityCount"], stats["ranIterations"], stats["didConverge"]) == (
            2,
            3,
            True,
        )
        ranked = await held.stream("labelPropagation", "communityId", "{consecutiveIds: true}")
        assert set(ranked.values()) == {0, 1} and _groups(ranked) == _groups(found)

    async def test_a_small_community_is_left_out_of_the_stream(self, holds):
        held = await holds(_HARMONIC, undirected=True)
        for algorithm in ("louvain", "leiden", "labelPropagation"):
            found = await held.stream(algorithm, "communityId", "{minCommunitySize: 3}")
            assert _groups(found) == ["Alice Bob Charles"], algorithm

    async def test_scc(self, holds):
        held = await holds(_SCC)
        found = await held.stream("scc", "componentId")
        assert _groups(found) == ["Alice Bridget Michael", "Charles", "Doug Mark"]
        assert (await held.one("scc.stats"))["componentCount"] == 3
        ranked = await held.stream("scc", "componentId", "{consecutiveIds: true}")
        assert set(ranked.values()) == {0, 1, 2}

    async def test_triangle_count(self, holds):
        held = await holds(_KNOWS, undirected=True)
        assert await held.stream("triangleCount", "triangleCount") == {
            "Michael": 3,
            "Chris": 2,
            "Will": 2,
            "Karin": 1,
            "Mark": 1,
            "Alice": 0,
        }
        stats = await held.one("triangleCount.stats")
        assert (stats["globalTriangleCount"], stats["nodeCount"]) == (3, 6)

    async def test_triangles_leave_out_a_node_above_max_degree(self, holds):
        held = await holds(_KNOWS, undirected=True)
        assert await held.stream("triangleCount", "triangleCount", "{maxDegree: 4}") == {
            "Michael": -1,
            **dict.fromkeys(("Alice", "Chris", "Karin", "Mark", "Will"), 0),
        }
        stats = await held.one("triangleCount.stats", "{maxDegree: 4}")
        assert stats["globalTriangleCount"] == 0

    async def test_local_clustering_coefficient(self, holds):
        held = await holds(_KNOWS, undirected=True)
        expected = {
            "Karin": 1.0,
            "Mark": 1.0,
            "Chris": 0.6666666666666666,
            "Will": 0.6666666666666666,
            "Michael": 0.3,
            "Alice": 0.0,
        }
        name = "localClusteringCoefficient"
        assert await held.stream(name, name) == pytest.approx(expected)
        stats = await held.one(f"{name}.stats")
        assert stats["averageClusteringCoefficient"] == pytest.approx(0.6055555555555555)
        await held.one("triangleCount.mutate", "{mutateProperty: 'triangles'}")
        assert await held.stream(
            name, name, "{triangleCountProperty: 'triangles'}"
        ) == pytest.approx(expected)

    async def test_a_count_max_degree_left_out_gives_no_coefficient(self, holds):
        """triangleCount answers -1 for a node above maxDegree, which is no count of triangles."""
        held = await holds(_KNOWS, undirected=True)
        await held.one("triangleCount.mutate", "{mutateProperty: 'triangles', maxDegree: 4}")
        with pytest.raises(ApiError) as caught:
            await held.rows(
                "localClusteringCoefficient.stream", "{triangleCountProperty: 'triangles'}"
            )
        assert caught.value.code == "gds.configuration_value"
        assert "triangleCountProperty" in str(caught.value)

    async def test_k_core(self, holds):
        held = await holds(_FRIENDS, undirected=True)
        assert await held.stream("kcore", "coreValue") == {
            **dict.fromkeys(("James", "Ian", "Bridget", "Alice"), 1),
            **dict.fromkeys(("Harry", "Charles"), 2),
            **dict.fromkeys(("Greg", "Filip", "Eli", "Doug"), 3),
        }
        assert (await held.one("kcore.stats"))["degeneracy"] == 3


@_loop
class TestOverTheCallersModel:
    _UNDIRECTED = "{TREATED_BY: {orientation: 'UNDIRECTED'}}"

    async def test_a_role_is_answered_for_the_nodes_it_reads(
        self,
        state,  # noqa: F811
        cypher,  # noqa: F811
        session_of,  # noqa: F811
    ):
        project = f"CALL gds.graph.project('g', ['Pet', 'Vet'], {self._UNDIRECTED})"
        got = {}
        for role, user in (("analyst", "ann"), ("dog_reader", "dee")):
            with session_of(user):
                await _call(state, role, project)
                rows = await _call(state, role, "CALL gds.degree.stream('g')")
                cores = await _call(state, role, "CALL gds.kcore.stats('g')")
            known = await _known(state)
            got[role] = {known[r["nodeId"]]: r["score"] for r in rows}
            assert cores[0]["degeneracy"] == 1
        assert got["analyst"] == {
            **{f"Pet|{i}": 1.0 for i in range(1, 5)},
            "Vet|10": 2.0,
            "Vet|11": 2.0,
        }
        # Vet 11 treats only cats, which dog_reader does not read.
        assert got["dog_reader"] == {"Pet|1": 1.0, "Pet|2": 1.0, "Vet|10": 2.0, "Vet|11": 0.0}

    async def test_a_direction_is_judged_over_the_types_asked_for(
        self,
        state,  # noqa: F811
        cypher,  # noqa: F811
        session_of,  # noqa: F811
    ):
        with session_of():
            await _call(
                state,
                "analyst",
                "CALL gds.graph.project('g', ['Pet', 'Vet'], "
                "{TREATED_BY: {orientation: 'UNDIRECTED'}, SEES: {orientation: 'NATURAL'}})",
            )
            with pytest.raises(ApiError) as caught:
                await _call(state, "analyst", "CALL gds.triangleCount.stats('g')")
            (row,) = await _call(
                state,
                "analyst",
                "CALL gds.triangleCount.stats('g', {relationshipTypes: ['TREATED_BY']})",
            )
        assert caught.value.code == "gds.undirected_only"
        assert row["globalTriangleCount"] == 0

    async def test_a_label_filter_counts_triangles_with_a_node_of_each_label(self):
        # By hand: p-q-r and q-r-s, where p is a Pet, q and r are Vets and s is a Shop.
        graph = _graph(["pq", "qr", "rp", "rs", "sq"], undirected=True)
        for name, label in zip("pqrs", ("Pet", "Vet", "Vet", "Shop")):
            graph.nodes[name]["labels"] = (label,)
        graph = view(graph)
        count = algorithms.triangle_count
        assert count(graph) == {"p": 1, "q": 2, "r": 2, "s": 1}
        assert count(graph, label_filter=["Pet"]) == {"p": 1, "q": 1, "r": 1, "s": 0}
        assert count(graph, label_filter=["Vet", "Vet", "Shop"]) == {"p": 0, "q": 1, "r": 1, "s": 1}
        assert set(count(graph, label_filter=["Pet", "Pet"]).values()) == {0}


# --- against networkx, on random graphs ------------------------------------------------------------


def _random(seed: int, *, directed: bool) -> tuple[nx.Graph, View]:
    graph = nx.gnp_random_graph(60, 0.05, seed=seed, directed=directed)
    return graph, _view(list(graph.edges()), undirected=not directed, nodes=graph)


@pytest.mark.parametrize("seed", range(5))
def test_centrality_matches_networkx(seed):
    graph, held = _random(seed, directed=True)
    assert algorithms.betweenness(held, False, None, None) == pytest.approx(
        nx.betweenness_centrality(graph, normalized=False)
    )
    assert algorithms.closeness(held, True) == pytest.approx(nx.closeness_centrality(graph))
    raw = nx.harmonic_centrality(graph)
    assert algorithms.harmonic(held) == pytest.approx({n: s / 59 for n, s in raw.items()})


@pytest.mark.parametrize("seed", range(5))
def test_eigenvector_converges_to_networkxs(seed):
    graph = nx.barabasi_albert_graph(40, 3, seed=seed)
    ranked = algorithms.eigenvector(_view(list(graph.edges()), undirected=True), 5000, 1e-13)
    assert ranked.did_converge
    assert ranked.scores == pytest.approx(nx.eigenvector_centrality_numpy(graph), abs=1e-9)


@pytest.mark.parametrize("seed", range(5))
def test_triangles_and_cores_match_networkx(seed):
    graph, held = _random(seed, directed=False)
    triangles = algorithms.triangle_count(held)
    assert triangles == nx.triangles(graph)
    assert algorithms.local_clustering_coefficient(held, triangles) == pytest.approx(
        nx.clustering(graph)
    )
    assert algorithms.k_core(held) == nx.core_number(graph)


@pytest.mark.parametrize("seed", range(10))
@pytest.mark.parametrize("directed", [False, True])
def test_louvain_is_as_modular_as_networkxs(seed, directed):
    graph, held = _random(seed, directed=directed)
    found = communities.louvain(held, 10, 10, 1e-4)
    assert found.modularities[-1] == pytest.approx(nx.community.modularity(graph, found.levels[-1]))
    theirs = nx.community.modularity(graph, nx.community.louvain_communities(graph, seed=1))
    assert found.modularities[-1] >= theirs - 0.05
    assert found.modularities == sorted(found.modularities)


@pytest.mark.parametrize("seed", range(10))
def test_leidens_communities_are_connected(seed):
    graph, held = _random(seed, directed=False)
    found = communities.leiden(held, 10, 1.0, 0.01, 1e-4, seed)
    assert found.modularities[-1] == pytest.approx(nx.community.modularity(graph, found.levels[-1]))
    theirs = nx.community.modularity(graph, nx.community.louvain_communities(graph, seed=1))
    assert found.modularities[-1] >= theirs - 0.05
    assert all(nx.is_connected(graph.subgraph(c)) for c in found.levels[-1])


def test_leidens_communities_are_connected_where_a_split_gains_less_than_the_tolerance():
    graph = nx.gnm_random_graph(3000, 4500, seed=1)
    found = communities.leiden(_view(list(graph.edges()), undirected=True), 10, 1.0, 0.01, 1e-4, 1)
    assert all(nx.is_connected(graph.subgraph(c)) for c in found.levels[-1])


def test_each_relationship_between_the_same_nodes_counts():
    # By hand: a - b twice and b - c once, so b has 3 relationships and the pair a, b two each.
    held = _view(["ab", "ab", "bc"], undirected=True)
    assert algorithms.degree(held, "NATURAL") == {"a": 2, "b": 3, "c": 1}
    assert algorithms.k_core(held) == {"a": 2, "b": 2, "c": 1}
    # s to t: two paths by u, whose first step is doubled, and one by v.
    held = _view(["su", "su", "ut", "sv", "vt"])
    assert algorithms.betweenness(held, False, None, None) == pytest.approx(
        {"s": 0, "u": 2 / 3, "t": 0, "v": 1 / 3}
    )


@pytest.mark.parametrize("nodes", ["", "ab"])
def test_a_graph_with_no_relationship(nodes):
    held = _view([], nodes=nodes)
    zeros = dict.fromkeys(nodes, 0)
    assert algorithms.article_rank(held, 0.85, 20, 1e-7).scores == pytest.approx(
        dict.fromkeys(nodes, 0.15)
    )
    assert algorithms.eigenvector(held, 20, 1e-7).did_converge
    assert algorithms.betweenness(held, False, None, None) == zeros
    assert algorithms.closeness(held, True) == zeros
    assert algorithms.harmonic(held) == zeros
    assert algorithms.k_core(held) == zeros
    assert algorithms.triangle_count(held) == zeros
    assert communities.label_propagation(held, 10).did_converge
    alone = [{n} for n in nodes]
    assert communities.louvain(held, 10, 10, 1e-4).levels == [alone]
    assert communities.leiden(held, 10, 1.0, 0.01, 1e-4, 0).levels == [alone]


def test_a_distance_search_works_in_pieces(monkeypatch):
    """REQ-1900: scipy holds the interpreter for a whole call, and a worker that does not answer
    its supervisor meanwhile is killed. A call takes fewer rows of a larger graph."""
    ring = [(n, (n + 1) % 50) for n in range(50)]  # 100 nodes and relationships
    held = _view(ring)
    asked: list[int] = []
    search = algorithms.csgraph.dijkstra

    def counted(a, *, unweighted, indices):
        asked.append(len(indices))
        return search(a, unweighted=unweighted, indices=indices)

    monkeypatch.setattr(algorithms.csgraph, "dijkstra", counted)
    whole = algorithms.closeness(held, True), algorithms.harmonic(held)
    assert asked == [50, 50]
    for at_once, calls in ((1_000, [10] * 5), (1, [1] * 50)):
        asked.clear()
        monkeypatch.setattr(algorithms, "_VISITED_AT_ONCE", at_once)
        assert algorithms.closeness(held, True) == pytest.approx(whole[0])
        assert asked == calls
        assert algorithms.harmonic(held) == pytest.approx(whole[1])
