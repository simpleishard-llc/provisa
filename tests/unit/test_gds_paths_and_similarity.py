# Copyright (c) 2026 Kenneth Stott
# Canary: f9b71a4f-4a29-45cf-a1ff-4f2ad21a8bb7
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2448: similarity, shortest paths, searches and spanning trees, called over Cypher.

The graphs and the answers are the published examples of the Neo4j Graph Data Science and APOC
manuals, or worked out by hand where the published answer reads a relationship weight, which a
projection holds none of. ``world`` is a graph the role reads from its tables (places and the
roads between them), so a path's nodes and relationships are the caller's own.
"""

# Requirements: REQ-2448

from __future__ import annotations

import dataclasses
import math

import networkx as nx
import pytest

from provisa.api.errors import ApiError
from provisa.core.builtin_commands import declared
from provisa.gql.label_map import CypherLabelMap, JunctionMapping, RelationshipMapping
from provisa.graph_analytics import catalog
from provisa.graph_analytics.catalog import Projection
from provisa.security.selected_domains import wildcards_within
from tests.unit.gds_graphs import compiled_graph, relationships_of
from tests.unit.test_gds_procedures import (  # noqa: F401
    _ROLES,
    _call,
    _graph,
    _known,
    _node,
    cypher,
    reads,
    session_of,
    state,
)

_loop = pytest.mark.asyncio(loop_scope="session")

_ROAD = ["AB", "AC", "AD", "BD", "CD", "CE", "DE", "DF", "EF"]
_WALK = ["AB", "AC", "BE", "CD"]
_LINK = ["DB", "DE", "BA", "BC", "AC", "CE", "FG"]
_LIKES = [
    *(("Alice", i) for i in ("Guitar", "Synthesizer", "Bongos")),
    *(("Bob", i) for i in ("Guitar", "Synthesizer")),
    ("Carol", "Bongos"),
    *(("Dave", i) for i in ("Guitar", "Trumpet", "Bongos")),
]
_PEOPLE = {
    "Alice": {"age": 24, "lotteryNumbers": [1, 3], "embedding": [1.0, 3.0]},
    "Bob": {"age": 73, "lotteryNumbers": [1, 2, 3], "embedding": [2.1, 1.6]},
    "Carol": {"age": 24, "lotteryNumbers": [3], "embedding": [1.5, 3.1]},
    "Dave": {"age": 48, "lotteryNumbers": [2, 4], "embedding": [0.6, 0.2]},
    "Eve": {"age": 67, "lotteryNumbers": [1, 5], "embedding": [1.8, 2.7]},
}


class _Held:
    """A graph held as projection ``g`` of the caller, its nodes known by name."""

    def __init__(self, state, relationships, undirected, nodes) -> None:  # noqa: F811
        self.state = state
        names = dict.fromkeys([*nodes, *(end for r in relationships for end in r)])
        self.ids = {name: i for i, name in enumerate(names, start=100)}
        self.names = {i: name for name, i in self.ids.items()}
        self.graph = nx.MultiDiGraph()
        for name, i in self.ids.items():
            held = nodes[name] if isinstance(nodes, dict) else {}
            self.graph.add_node(i, labels=("Node",), properties=dict(held))
        for a, b in relationships:
            self.graph.add_edge(self.ids[a], self.ids[b], type="LINK")
            if undirected:
                self.graph.add_edge(self.ids[b], self.ids[a], type="LINK")
        self.undirected = undirected

    async def add(self) -> _Held:
        await catalog.add(
            self.state,
            Projection(
                name="g",
                graph=compiled_graph(self.graph),
                projected={"nodeProjection": {}, "relationshipProjection": {}},
                configuration={},
                orientations={"LINK": "UNDIRECTED" if self.undirected else "NATURAL"},
            ),
        )
        return self

    async def rows(self, procedure: str, **config) -> list[dict]:
        return await _call(
            self.state, "analyst", f"CALL gds.{procedure}('g', $config)", {"config": config}
        )

    async def one(self, procedure: str, **config) -> dict:
        (row,) = await self.rows(procedure, **config)
        return row

    async def alike(self, procedure: str, **config) -> dict[tuple[str, str], float]:
        rows = await self.rows(f"{procedure}.stream", **config)
        assert all(set(r) == {"node1", "node2", "similarity"} for r in rows)
        return {(self.names[r["node1"]], self.names[r["node2"]]): r["similarity"] for r in rows}

    async def added(self, kind: str) -> list[tuple[str, str, dict]]:
        """The relationships of type ``kind`` the projection now holds."""
        held = await catalog.get(self.state, "g")
        return [
            (self.names[a], self.names[b], d.get("properties", {}))
            for a, b, d in relationships_of(held.graph)
            if d["type"] == kind
        ]


@pytest.fixture
def holds(state, session_of):  # noqa: F811
    async def held(relationships, *, undirected: bool = False, nodes=()) -> _Held:
        return await _Held(state, relationships, undirected, nodes).add()

    with session_of():
        yield held


@pytest.fixture
def pathless(monkeypatch, cypher):  # noqa: F811
    """The stream's rows without their path, for a projection whose nodes no table holds; each
    path's nodes, type and costs are kept."""
    from provisa.graph_analytics import path_values

    walks: list = []

    async def paths_of(_state, _role, _procedure, asked):
        walks.extend(asked)
        return [None for _ in asked]

    monkeypatch.setattr(path_values, "paths_of", paths_of)
    return walks


_MILLIS = {"preProcessingMillis", "computeMillis", "postProcessingMillis"}


@_loop
class TestShortestPath:
    async def test_the_shortest_path_to_a_target(self, holds, pathless):
        """By hand: A leads to D and D to F, and no relationship joins A and F: two steps."""
        held = await holds(_ROAD)
        a, d, f = (held.ids[n] for n in "ADF")
        rows = await held.rows("shortestPath.dijkstra.stream", sourceNode=a, targetNodes=f)
        assert rows == [
            {
                "index": 0,
                "sourceNode": a,
                "targetNode": f,
                "totalCost": 2.0,
                "nodeIds": [a, d, f],
                "costs": [0.0, 1.0, 2.0],
                "path": None,
            }
        ]
        assert [(w.kind, list(w.nodes), w.costs) for w in pathless] == [
            ("PATH_0", [a, d, f], [0.0, 1.0, 2.0])
        ]

    async def test_several_targets_are_answered_nearest_first(self, holds, pathless):
        held = await holds(_ROAD)
        a, d, f = (held.ids[n] for n in "ADF")
        rows = await held.rows("shortestPath.dijkstra.stream", sourceNode=a, targetNodes=[f, d])
        assert [(r["index"], r["targetNode"], r["totalCost"]) for r in rows] == [
            (0, d, 1.0),
            (1, f, 2.0),
        ]
        assert [w.kind for w in pathless] == ["PATH_0", "PATH_1"]

    async def test_a_target_that_is_not_reached_has_no_row(self, holds, pathless):
        held = await holds(_ROAD)
        config = {"sourceNode": held.ids["F"], "targetNodes": held.ids["A"]}
        assert await held.rows("shortestPath.dijkstra.stream", **config) == []

    async def test_mutate_adds_a_relationship_for_each_path(self, holds):
        held = await holds(_ROAD)
        row = await held.one(
            "shortestPath.dijkstra.mutate",
            sourceNode=held.ids["A"],
            targetNodes=held.ids["F"],
            mutateRelationshipType="PATH",
        )
        assert set(row) == _MILLIS | {"relationshipsWritten", "mutateMillis", "configuration"}
        assert row["relationshipsWritten"] == 1
        assert await held.added("PATH") == [("A", "F", {"totalCost": 2.0})]

    async def test_all_pairs(self, holds):
        """By hand: every pair joined by a path, none for the others and none of a node to
        itself, as Neo4j answers them."""
        held = await holds(["AB", "BC", "AC", "CD"], nodes="ABCDE")
        rows = await held.rows("allShortestPaths.stream")
        assert all(set(r) == {"sourceNodeId", "targetNodeId", "distance"} for r in rows)
        found = {
            held.names[r["sourceNodeId"]] + held.names[r["targetNodeId"]]: r["distance"]
            for r in rows
        }
        assert found == {"AB": 1.0, "AC": 1.0, "AD": 2.0, "BC": 1.0, "BD": 2.0, "CD": 1.0}


@_loop
class TestSearch:
    @pytest.mark.parametrize(
        ("search", "config", "visited"),
        [
            ("bfs", {}, "ABCED"),
            ("bfs", {"targetNodes": "DE"}, "ABCE"),
            ("bfs", {"maxDepth": 1}, "ABC"),
            ("dfs", {}, "ACDBE"),
            ("dfs", {"targetNodes": "DE"}, "ACD"),
            ("dfs", {"maxDepth": 1}, "ACB"),
        ],
    )
    async def test_the_nodes_in_the_order_they_are_visited(
        self, holds, pathless, search, config, visited
    ):
        held = await holds(_WALK, nodes="ABCDE")
        if "targetNodes" in config:
            config = {"targetNodes": [held.ids[n] for n in config["targetNodes"]]}
        (row,) = await held.rows(f"{search}.stream", sourceNode=held.ids["A"], **config)
        assert row["sourceNode"] == held.ids["A"]
        assert "".join(held.names[n] for n in row["nodeIds"]) == visited
        assert [(w.kind, w.costs) for w in pathless] == [("NEXT", None)]

    @pytest.mark.parametrize("search", ["bfs", "dfs"])
    async def test_mutate_adds_the_line_it_walked(self, holds, search):
        held = await holds(_WALK, nodes="ABCDE")
        row = await held.one(
            f"{search}.mutate", sourceNode=held.ids["A"], mutateRelationshipType="WENT"
        )
        assert row["relationshipsWritten"] == 4
        assert set(row) == _MILLIS | {"relationshipsWritten", "mutateMillis", "configuration"}
        assert ("A", "B" if search == "bfs" else "C", {}) in await held.added("WENT")

    async def test_bfs_stats(self, holds):
        held = await holds(_WALK)
        row = await held.one("bfs.stats", sourceNode=held.ids["A"])
        assert set(row) == _MILLIS | {"configuration"}


@_loop
class TestSpanningTree:
    async def test_every_node_the_source_reaches_once(self, holds):
        held = await holds(_LINK, undirected=True)
        rows = await held.rows("spanningTree.stream", sourceNode=held.ids["D"])
        parents = {held.names[r["nodeId"]]: held.names[r["parentId"]] for r in rows}
        assert set(parents) == set("ABCDE")
        assert parents["D"] == "D"
        assert {held.names[r["nodeId"]]: r["weight"] for r in rows} == {
            **dict.fromkeys("ABCE", 1.0),
            "D": 0.0,
        }
        tree = nx.Graph([(n, p) for n, p in parents.items() if n != p])
        assert nx.is_tree(tree)
        assert all((n + p) in _LINK or (p + n) in _LINK for n, p in tree.edges)

    async def test_stats_and_mutate(self, holds):
        held = await holds(_LINK, undirected=True)
        stats = await held.one("spanningTree.stats", sourceNode=held.ids["D"])
        summed = {"effectiveNodeCount", "totalWeight", "configuration"}
        assert set(stats) == summed | _MILLIS - {"postProcessingMillis"}
        # The published example's effectiveNodeCount; four relationships join five nodes.
        assert (stats["effectiveNodeCount"], stats["totalWeight"]) == (5, 4.0)
        config = {"mutateRelationshipType": "TREE", "mutateProperty": "w"}
        row = await held.one("spanningTree.mutate", sourceNode=held.ids["D"], **config)
        assert set(row) == set(stats) | {"mutateMillis", "relationshipsWritten"}
        assert row["relationshipsWritten"] == 4
        added = await held.added("TREE")
        assert [p for _, _, p in added] == [{"w": 1.0}] * 4
        assert ("D", "B", {"w": 1.0}) in added  # from the parent to the child

    async def test_a_directed_projection_is_refused(self, holds):
        held = await holds(_LINK)
        with pytest.raises(ApiError) as caught:
            await held.rows("spanningTree.stream", sourceNode=held.ids["D"])
        assert caught.value.code == "gds.undirected_only"


def _each_way(pairs: dict) -> dict:
    return {**pairs, **{(b, a): v for (a, b), v in pairs.items()}}


@_loop
class TestNodeSimilarity:
    @pytest.mark.parametrize(
        ("config", "answer"),
        [
            (
                {},
                _each_way(
                    {
                        ("Alice", "Bob"): 2 / 3,
                        ("Alice", "Dave"): 0.5,
                        ("Alice", "Carol"): 1 / 3,
                        ("Carol", "Dave"): 1 / 3,
                        ("Bob", "Dave"): 0.25,
                    }
                ),
            ),
            (
                {"topK": 1},
                {
                    ("Alice", "Bob"): 2 / 3,
                    ("Bob", "Alice"): 2 / 3,
                    ("Carol", "Alice"): 1 / 3,
                    ("Dave", "Alice"): 0.5,
                },
            ),
            (
                {"bottomK": 1},
                {
                    ("Alice", "Carol"): 1 / 3,
                    ("Bob", "Dave"): 0.25,
                    ("Carol", "Alice"): 1 / 3,
                    ("Dave", "Bob"): 0.25,
                },
            ),
            (
                {"topK": 1, "topN": 3},
                {("Alice", "Bob"): 2 / 3, ("Bob", "Alice"): 2 / 3, ("Dave", "Alice"): 0.5},
            ),
            ({"degreeCutoff": 3}, _each_way({("Alice", "Dave"): 0.5})),
            (
                {"similarityCutoff": 0.5},
                _each_way({("Alice", "Bob"): 2 / 3, ("Alice", "Dave"): 0.5}),
            ),
        ],
    )
    async def test_the_published_examples(self, holds, config, answer):
        held = await holds(_LIKES, nodes=["Alice", "Bob", "Carol", "Dave", "Eve"])
        assert await held.alike("nodeSimilarity", **config) == pytest.approx(answer)

    @pytest.mark.parametrize(
        ("metric", "alike"),
        [
            # Alice leads to three, Bob to two of them.
            ("overlap", 1.0),
            ("COSINE", 2 / math.sqrt(6)),
            ({"TVERSKY_INDEX": {"alpha": 1.0, "beta": 1.0}}, 2 / 3),
            ({"TVERSKY_INDEX": {"alpha": 0.5, "beta": 0.5}}, 4 / 5),
        ],
    )
    async def test_each_metric(self, holds, metric, alike):
        held = await holds(_LIKES)
        found = await held.alike("nodeSimilarity", similarityMetric=metric)
        assert found[("Alice", "Bob")] == pytest.approx(alike)

    async def test_stats_and_mutate(self, holds):
        held = await holds(_LIKES)
        stats = await held.one("nodeSimilarity.stats")
        summed = {"nodesCompared", "similarityDistribution", "configuration"}
        assert set(stats) == summed | _MILLIS | {"similarityPairs"}
        assert (stats["nodesCompared"], stats["similarityPairs"]) == (4, 10)
        spread = stats["similarityDistribution"]
        assert set(spread) == {"min", "max", "mean", "stdDev"} | {
            f"p{n}" for n in (1, 5, 10, 25, 50, 75, 90, 95, 99, 100)
        }
        assert spread["mean"] == pytest.approx((2 / 3 + 0.5 + 1 / 3 + 1 / 3 + 0.25) / 5)
        row = await held.one(
            "nodeSimilarity.mutate",
            topK=1,
            mutateRelationshipType="SIMILAR",
            mutateProperty="score",
        )
        assert set(row) == summed | _MILLIS | {"mutateMillis", "relationshipsWritten"}
        assert row["relationshipsWritten"] == 4
        added = {(a, b): p["score"] for a, b, p in await held.added("SIMILAR")}
        assert added[("Dave", "Alice")] == 0.5

    @pytest.mark.parametrize(
        ("config", "code"),
        [
            ({"topK": 10, "bottomK": 10}, "gds.similarity_limits"),
            ({"topN": 1, "bottomN": 1}, "gds.similarity_limits"),
            ({"topK": 0}, "gds.configuration_value"),
            ({"similarityMetric": "PEARSON"}, "gds.configuration_value"),
            ({"relationshipWeightProperty": "w"}, "gds.not_projected"),
            ({"noSuchKey": 1}, "gds.unexpected_configuration_key"),
        ],
    )
    async def test_what_it_refuses(self, holds, config, code):
        held = await holds(_LIKES)
        with pytest.raises(ApiError) as caught:
            await held.rows("nodeSimilarity.stream", **config)
        assert caught.value.code == code


@_loop
class TestNearestNeighbours:
    async def test_the_published_example_by_age(self, holds):
        held = await holds([], nodes=_PEOPLE)
        assert await held.alike("knn", nodeProperties="age", topK=1) == pytest.approx(
            {
                ("Alice", "Carol"): 1.0,
                ("Carol", "Alice"): 1.0,
                ("Bob", "Eve"): 1 / 7,
                ("Eve", "Bob"): 1 / 7,
                ("Dave", "Eve"): 0.05,
            }
        )

    async def test_the_published_example_by_several_properties(self, holds):
        held = await holds([], nodes=_PEOPLE)
        compared = [{"embedding": "EUCLIDEAN"}, "age", {"lotteryNumbers": "OVERLAP"}]
        assert await held.alike("knn", nodeProperties=compared, topK=1) == pytest.approx(
            {
                ("Alice", "Carol"): 0.8874315534,
                ("Carol", "Alice"): 0.8874315534,
                ("Bob", "Carol"): 0.4674429487,
                ("Eve", "Bob"): 0.3700361866,
                ("Dave", "Bob"): 0.2887113179,
            }
        )

    @pytest.mark.parametrize(
        ("compared", "alike"),
        [
            # Alice and Bob, by hand. Shared numbers 1 and 3 of 1, 2 and 3.
            ("lotteryNumbers", 2 / 3),
            ({"lotteryNumbers": "JACCARD"}, 2 / 3),
            ({"lotteryNumbers": "OVERLAP"}, 1.0),
            ("embedding", (1 + (2.1 + 4.8) / math.sqrt(10 * (2.1**2 + 1.6**2))) / 2),
            ({"embedding": "EUCLIDEAN"}, 1 / (1 + math.hypot(1.1, 1.4))),
            # One rises where the other falls.
            ({"embedding": "PEARSON"}, 0.0),
        ],
    )
    async def test_each_metric(self, holds, compared, alike):
        held = await holds([], nodes=_PEOPLE)
        found = await held.alike("knn", nodeProperties=compared)
        assert found[("Alice", "Bob")] == pytest.approx(alike)

    async def test_stats_and_mutate(self, holds):
        held = await holds([], nodes=_PEOPLE)
        summed = {
            "ranIterations",
            "didConverge",
            "nodePairsConsidered",
            "nodesCompared",
            "similarityDistribution",
            "configuration",
        }
        stats = await held.one("knn.stats", nodeProperties="age", topK=1)
        assert set(stats) == summed | _MILLIS | {"similarityPairs"}
        assert (stats["nodesCompared"], stats["similarityPairs"]) == (5, 5)
        config = {"mutateRelationshipType": "SIMILAR", "mutateProperty": "score"}
        row = await held.one("knn.mutate", nodeProperties="age", topK=1, **config)
        assert set(row) == summed | _MILLIS | {"mutateMillis", "relationshipsWritten"}
        assert row["relationshipsWritten"] == 5
        assert ("Alice", "Carol", {"score": 1.0}) in await held.added("SIMILAR")

    @pytest.mark.parametrize(
        ("config", "code"),
        [
            ({}, "gds.configuration_missing"),
            ({"nodeProperties": "height"}, "gds.node_property_missing"),
            ({"nodeProperties": {"age": "COSINE"}}, "gds.similarity_metric"),
            ({"nodeProperties": {"embedding": "JACCARD"}}, "gds.similarity_metric"),
        ],
    )
    async def test_what_it_refuses(self, holds, config, code):
        held = await holds([], nodes=_PEOPLE)
        with pytest.raises(ApiError) as caught:
            await held.rows("knn.stream", **config)
        assert caught.value.code == code


@_loop
class TestRefusals:
    @pytest.mark.parametrize("procedure", ["bfs.stream", "dfs.stream", "spanningTree.stream"])
    async def test_a_source_is_mandatory_and_in_the_graph(self, holds, procedure):
        held = await holds(_LINK, undirected=True)
        for config, code in (
            ({}, "gds.configuration_missing"),
            ({"sourceNode": 7}, "gds.node_not_projected"),
            ({"sourceNode": "D"}, "gds.configuration_value"),
        ):
            with pytest.raises(ApiError) as caught:
                await held.rows(procedure, **config)
            assert caught.value.code == code

    async def test_a_path_needs_a_target(self, holds):
        held = await holds(_ROAD)
        with pytest.raises(ApiError) as caught:
            await held.rows("shortestPath.dijkstra.stream", sourceNode=held.ids["A"])
        assert caught.value.code == "gds.configuration_missing"

    async def test_a_relationship_weight_is_refused(self, holds):
        held = await holds(_ROAD)
        with pytest.raises(ApiError) as caught:
            await held.rows("allShortestPaths.stream", relationshipWeightProperty="cost")
        assert caught.value.code == "gds.not_projected"

    async def test_mutate_names_its_type_and_no_type_held(self, holds):
        held = await holds(_WALK)
        source = held.ids["A"]
        for config, code in (
            ({}, "gds.mutate_relationship_type_missing"),
            ({"mutateRelationshipType": "LINK"}, "gds.relationship_type_exists"),
        ):
            with pytest.raises(ApiError) as caught:
                await held.rows("bfs.mutate", sourceNode=source, **config)
            assert caught.value.code == code

    async def test_what_mutate_added_is_listed_and_read_by_the_next(self, holds, state):  # noqa: F811
        held = await holds(_LIKES)
        await held.one(
            "nodeSimilarity.mutate",
            topK=1,
            mutateRelationshipType="SIMILAR",
            mutateProperty="score",
        )
        (row,) = await _call(state, "analyst", "CALL gds.graph.list('g')")
        assert row["schema"]["relationships"] == {"LINK": {}, "SIMILAR": {"score": "Float"}}
        assert row["schemaWithOrientation"]["relationships"]["SIMILAR"]["direction"] == "DIRECTED"
        rows = await held.rows("wcc.stream", relationshipTypes=["SIMILAR"])
        assert len({r["componentId"] for r in rows if held.names[r["nodeId"]] in _PEOPLE}) == 1


# --- over tables the role reads --------------------------------------------------------------------


def _roads(kind: str) -> RelationshipMapping:
    return RelationshipMapping(
        rel_type=kind,
        source_label="Place",
        target_label="Place",
        join_source_column="id",
        join_target_column="id",
        field_name=kind.lower(),
        via=JunctionMapping(
            catalog_name="pg",
            schema_name="public",
            table_name="roads",
            type_name="Road",
            source_columns=("a",),
            target_columns=("b",),
            source_types=(("integer", "integer"),),
            target_types=(("integer", "integer"),),
            type_column="kind",
            type_value=kind,
            attributes={"dist": "dist"},
            attribute_types=(("dist", "double"),),
        ),
    )


@pytest.fixture
def world(state, reads, cypher, session_of):  # noqa: F811
    """Places and the roads between them: APOC's simple-paths example (A to D by ROAD) and its
    dijkstra one (London to Manchester by RAIL), and what runs a statement over them."""
    for fn in declared():
        if fn["name"].startswith("apoc_"):
            fn["visible_to"] = list(_ROLES)
            state.tracked_functions[fn["name"]] = fn
    reads.execute("CREATE TABLE pg.public.places (id INTEGER, name VARCHAR)")
    names = ["A", "B", "C", "D", "London", "Birmingham", "Manchester"]
    reads.executemany("INSERT INTO pg.public.places VALUES (?, ?)", list(enumerate(names, start=1)))
    reads.execute("CREATE TABLE pg.public.roads (a INTEGER, b INTEGER, kind VARCHAR, dist DOUBLE)")
    at = {n: i for i, n in enumerate(names, start=1)}
    reads.executemany(
        "INSERT INTO pg.public.roads VALUES (?, ?, ?, ?)",
        [
            *((at[a], at[b], "ROAD", None) for a, b in ("AB", "BC", "CD", "BD", "AC", "AD")),
            (at["London"], at["Birmingham"], "RAIL", 82.0),
            (at["Birmingham"], at["Manchester"], "RAIL", 35.0),
            (at["London"], at["Manchester"], "RAIL", 130.0),
        ],
    )
    graph = CypherLabelMap(
        nodes={"Place": _node("Place", "places", 3, ["name"])},
        relationships={"ROAD": _roads("ROAD"), "RAIL": _roads("RAIL")},
    )
    cypher.graphs["analyst"] = graph

    async def run(query: str, **params) -> list[list]:
        _, rows, _ = await cypher.execute(query, params, "analyst", roles=["analyst"])
        return rows

    with session_of():
        yield run


def _named(path: dict) -> list[str]:
    return [n["properties"]["name"] for n in path["nodes"]]


async def _projected(state, orientation: str = "NATURAL") -> None:  # noqa: F811
    await _call(
        state,
        "analyst",
        f"CALL gds.graph.project('g', 'Place', {{ROAD: {{orientation: '{orientation}'}}}})",
    )


@_loop
class TestNodesAndPathsOfAStatement:
    async def test_a_matched_node_is_the_source_and_the_target(self, state, world):  # noqa: F811
        """The manual's own query, over the nodes a MATCH found."""
        await _projected(state)
        ((name, cost, names, path),) = await world(
            "MATCH (source:Place {name: 'A'}), (target:Place {name: 'D'}) "
            "CALL gds.shortestPath.dijkstra.stream('g', {sourceNode: source, targetNodes: target}) "
            "YIELD index, sourceNode, targetNode, totalCost, nodeIds, costs, path "
            "RETURN gds.util.asNode(targetNode).name AS name, totalCost, "
            "[nodeId IN nodeIds | gds.util.asNode(nodeId).name] AS names, nodes(path) AS path"
        )
        assert (name, cost, names) == ("D", 1.0, ["A", "D"])
        assert [n["properties"]["name"] for n in path] == ["A", "D"]

    async def test_a_call_answers_each_matched_node_its_own_rows(self, state, world):  # noqa: F811
        await _projected(state)
        rows = await world(
            "MATCH (s:Place) WHERE s.name IN ['A', 'C'] "
            "CALL gds.bfs.stream('g', {sourceNode: s}) YIELD nodeIds "
            "RETURN s.name AS start, [i IN nodeIds | gds.util.asNode(i).name] AS names "
            "ORDER BY start"
        )
        assert rows == [["A", ["A", "B", "C", "D"]], ["C", ["C", "D"]]]

    async def test_a_node_a_with_carries_and_its_id(self, state, world):  # noqa: F811
        await _projected(state)
        for given in ("s", "id(s)"):
            rows = await world(
                "MATCH (s:Place {name: 'B'}) WITH s "
                f"CALL gds.bfs.stream('g', {{sourceNode: {given}, maxDepth: 1}}) "
                "YIELD path RETURN s.name, length(path), [n IN nodes(path) | n.name]"
            )
            assert rows == [["B", 2, ["B", "C", "D"]]]

    async def test_a_list_of_matched_nodes_a_with_names(self, state, world):  # noqa: F811
        """The manual's breadth-first example with target nodes."""
        await _projected(state)
        ((path,),) = await world(
            "MATCH (source:Place {name: 'A'}), (c:Place {name: 'C'}), (d:Place {name: 'D'}) "
            "WITH source, [c, d] AS targetNodes "
            "CALL gds.bfs.stream('g', {sourceNode: source, targetNodes: targetNodes}) "
            "YIELD path RETURN path"
        )
        assert _named(path) == ["A", "B", "C"]

    async def test_no_node_matched_makes_no_call(self, state, world):  # noqa: F811
        await _projected(state)
        rows = await world(
            "MATCH (s:Place {name: 'Nowhere'}) CALL gds.bfs.stream('g', {sourceNode: s}) "
            "YIELD path RETURN path"
        )
        assert rows == []

    @pytest.mark.parametrize(("source", "target"), [("D", "A"), ("Nowhere", "A")])
    async def test_an_answer_with_no_row_names_no_node(self, state, world, source, target):  # noqa: F811
        """No path leads from D to A, and no place is called Nowhere."""
        await _projected(state)
        rows = await world(
            f"MATCH (s:Place {{name: '{source}'}}), (t:Place {{name: '{target}'}}) "
            "CALL gds.shortestPath.dijkstra.stream('g', {sourceNode: s, targetNodes: t}) "
            "YIELD targetNode, nodeIds, path RETURN gds.util.asNode(targetNode).name AS name, "
            "[i IN nodeIds | gds.util.asNode(i).name] AS names, "
            "size(gds.util.asNodes(nodeIds)) AS n, length(path) AS steps"
        )
        assert rows == []

    async def test_a_path_over_bolt(self, state, world):  # noqa: F811
        """A path column is a path to a driver: its nodes the graph's own, by the ids every
        client knows, and its relationships the walk's."""
        await _projected(state)
        known = {v: k for k, v in (await _known(state)).items()}
        call = (
            "CALL gds.shortestPath.dijkstra.stream('g', {sourceNode: $a, targetNodes: $d}) "
            "YIELD path"
        )
        ends = {"a": known["Place|1"], "d": known["Place|4"]}
        ((composed,),) = await world(f"{call} RETURN path", **ends)
        (alone,) = await _call(state, "analyst", call, ends)
        for path in (composed, alone["path"]):
            read = _over_bolt(path)
            assert [n["name"] for n in read.nodes] == ["A", "D"]
            assert [n.id for n in read.nodes] == [ends["a"], ends["d"]]
            (step,) = read.relationships
            assert (step.type, dict(step)) == ("PATH_0", {"cost": 1.0})
            assert step.start_node.id == ends["a"]
        first, second = (_over_bolt(p).relationships[0].id for p in (composed, alone["path"]))
        assert first == second


def _over_bolt(path: dict):
    """``path`` as the Neo4j driver reads what Bolt sends of it."""
    from neo4j._codec.hydration.v1 import HydrationHandler
    from neo4j._codec.packstream.v1 import UnpackableBuffer, Unpacker

    from provisa.bolt.packstream import pack

    buffer = UnpackableBuffer(bytearray(pack(path)))
    hydration = HydrationHandler().new_hydration_scope()
    return Unpacker(buffer).unpack(hydration.hydration_hooks)


@_loop
class TestApoc:
    async def test_dijkstra_as_published(self, state, world):  # noqa: F811
        ((names, weight, dists),) = await world(
            "MATCH (a:Place {name: 'London'}), (b:Place {name: 'Manchester'}) "
            "CALL apoc.algo.dijkstra(a, b, 'RAIL', 'dist') YIELD path, weight "
            "RETURN [n IN nodes(path) | n.name] AS names, weight, "
            "[r IN relationships(path) | r.dist] AS dists"
        )
        assert (names, weight, dists) == (
            ["London", "Birmingham", "Manchester"],
            117.0,
            [82.0, 35.0],
        )

    async def test_several_paths_the_cheapest_first(self, state, world):  # noqa: F811
        rows = await world(
            "MATCH (a:Place {name: 'London'}), (b:Place {name: 'Manchester'}) "
            "CALL apoc.algo.dijkstra(a, b, 'RAIL>', 'dist', 0.0, 5) YIELD path, weight "
            "RETURN weight, length(path) ORDER BY weight"
        )
        assert rows == [[117.0, 2], [130.0, 1]]

    async def test_a_relationship_with_no_weight(self, state, world):  # noqa: F811
        ends = "MATCH (a:Place {name: 'A'}), (d:Place {name: 'D'}) "
        with pytest.raises(ApiError) as caught:
            await world(
                f"{ends} CALL apoc.algo.dijkstra(a, d, 'ROAD>', 'dist') YIELD weight RETURN weight"
            )
        assert caught.value.code == "apoc.weight_missing"
        assert await world(
            f"{ends} CALL apoc.algo.dijkstra(a, d, 'ROAD>', 'dist', 2.5) YIELD weight RETURN weight"
        ) == [[2.5]]

    async def test_simple_paths_as_published(self, state, world):  # noqa: F811
        rows = await world(
            "MATCH (a:Place {name: 'A'}), (d:Place {name: 'D'}) "
            "CALL apoc.algo.allSimplePaths(a, d, 'ROAD>', 2) YIELD path "
            "RETURN [n IN nodes(path) | n.name] AS names, length(path)"
        )
        assert sorted(rows) == [[["A", "B", "D"], 2], [["A", "C", "D"], 2], [["A", "D"], 1]]

    async def test_a_longer_bound_reaches_the_longer_path(self, state, world):  # noqa: F811
        rows = await world(
            "MATCH (a:Place {name: 'A'}), (d:Place {name: 'D'}) "
            "CALL apoc.algo.allSimplePaths(a, d, 'ROAD>', 3) YIELD path RETURN path"
        )
        assert sorted("".join(_named(p)) for (p,) in rows) == ["ABCD", "ABD", "ACD", "AD"]

    async def test_a_relationship_walked_against_its_direction(self, state, world):  # noqa: F811
        """The relationship keeps its own ends and properties, and Bolt says it was walked back."""
        ((path,),) = await world(
            "MATCH (a:Place {name: 'Manchester'}), (b:Place {name: 'Birmingham'}) "
            "CALL apoc.algo.allSimplePaths(a, b, '<RAIL', 1) YIELD path RETURN path"
        )
        read = _over_bolt(path)
        (step,) = read.relationships
        assert [n["name"] for n in read.nodes] == ["Manchester", "Birmingham"]
        assert (step.start_node["name"], step.end_node["name"]) == ("Birmingham", "Manchester")
        assert (step.type, dict(step)) == ("RAIL", {"dist": 35.0})
        ((held,),) = await world(
            "MATCH (:Place {name: 'Birmingham'})-[r:RAIL]->(:Place {name: 'Manchester'}) RETURN r"
        )
        assert step.id == held["identity"]

    @pytest.mark.parametrize(
        ("config", "answer"),
        [
            ("{relationshipFilter: 'ROAD>'}", {"A", "AB", "AC", "AD"}),
            ("{relationshipFilter: 'ROAD>', minLevel: 1}", {"AB", "AC", "AD"}),
            ("{relationshipFilter: 'ROAD>', minLevel: 1, maxLevel: 0}", set()),
            ("{relationshipFilter: 'ROAD>', limit: 1}", {"A"}),
            ("{relationshipFilter: 'ROAD>', denylistNodes: [d]}", {"A", "AB", "AC"}),
            ("{relationshipFilter: 'ROAD>', endNodes: [d]}", {"AD"}),
            ("{relationshipFilter: 'ROAD>', terminatorNodes: [d]}", {"AD"}),
            ("{relationshipFilter: 'ROAD>', labelFilter: '-Place'}", {"A"}),
            ("{relationshipFilter: 'ROAD>', labelFilter: '>Place', limit: 1}", {"AB"}),
            ("{relationshipFilter: 'RAIL'}", {"A"}),
            ("{relationshipFilter: '<ROAD'}", {"A"}),
        ],
    )
    async def test_the_spanning_tree(self, state, world, config, answer):  # noqa: F811
        rows = await world(
            "MATCH (a:Place {name: 'A'}), (d:Place {name: 'D'}) "
            f"CALL apoc.path.spanningTree(a, {config}) YIELD path RETURN path"
        )
        assert {"".join(_named(p)) for (p,) in rows} == answer

    async def test_depth_first_goes_on_from_the_node_found_last(self, state, world):  # noqa: F811
        rows = await world(
            "MATCH (a:Place {name: 'A'}) CALL apoc.path.spanningTree(a, "
            "{relationshipFilter: 'ROAD>', bfs: false}) YIELD path RETURN path"
        )
        assert ["".join(_named(p)) for (p,) in rows] == ["A", "AB", "ABC", "ABCD"]

    @pytest.mark.parametrize(
        ("config", "code"),
        [
            ("{relationshipFilter: 'ROAD>,RAIL>'}", "apoc.sequence"),
            ("{labelFilter: '+Place,-Place'}", "apoc.sequence"),
            ("{minLevel: 2}", "apoc.argument_value"),
            ("{sequence: 'Place,ROAD>'}", "gds.unexpected_configuration_key"),
        ],
    )
    async def test_what_the_spanning_tree_refuses(self, state, world, config, code):  # noqa: F811
        with pytest.raises(ApiError) as caught:
            await world(
                f"MATCH (a:Place {{name: 'A'}}) CALL apoc.path.spanningTree(a, {config}) "
                "YIELD path RETURN path"
            )
        assert caught.value.code == code

    async def test_a_read_the_role_s_cap_would_cut_is_refused(self, state, world):  # noqa: F811
        state.roles["analyst"]["max_rows"] = 2
        with pytest.raises(ApiError) as caught:
            await world(
                "MATCH (a:Place {name: 'A'}) CALL apoc.path.spanningTree(a, "
                "{relationshipFilter: 'ROAD>'}) YIELD path RETURN path"
            )
        assert caught.value.code == "apoc.row_cap"

    async def test_a_node_the_caller_does_not_read_is_refused(self, state, world):  # noqa: F811
        with pytest.raises(ApiError) as caught:
            await _call(
                state,
                "analyst",
                "CALL apoc.path.spanningTree($id, {}) YIELD path",
                {"id": 987654},
            )
        assert caught.value.code == "apoc.node_not_found"

    async def test_a_path_holds_only_what_the_role_reads(self, state, world, cypher):  # noqa: F811
        """dog_reader's row rule keeps the cats from it: the vet that treats only cats leads
        nowhere, and no cat is a step of a path."""
        cypher.graphs["analyst"] = _graph("pets")
        found = {}
        for role in _ROLES:
            _, rows, _ = await cypher.execute(
                "MATCH (v:Vet) CALL apoc.path.spanningTree(v, {relationshipFilter: '<TREATED_BY', "
                "minLevel: 1}) YIELD path RETURN path",
                {},
                role,
                roles=[role],
            )
            found[role] = {tuple(_named(p)) for (p,) in rows}
        dogs = {("ada", "rex"), ("ada", "fido")}
        assert found == {"analyst": dogs | {("bo", "tom"), ("bo", "kit")}, "dog_reader": dogs}

    async def test_a_filter_of_no_type_takes_what_an_untyped_hop_does(
        self,
        world,
        cypher,  # noqa: F811
        reads,  # noqa: F811
    ):  # noqa: F811
        """A link of every row to one, as each table's rows have to its registration, is no step
        of a walk that names no type; nor is a relationship that leaves the domains selected."""
        graph = cypher.graphs["analyst"]
        vet = dataclasses.replace(_node("Vet", "vets", 2, ["name"]), domain_id="care")
        place = dataclasses.replace(graph.nodes["Place"], domain_id="maps")
        kept = RelationshipMapping("KEPT_BY", "Place", "Vet", "id", "id", "kept_by")
        listed = RelationshipMapping(
            "LISTED", "Place", "Vet", "id", "name", "listed", source_constant="ada"
        )
        cypher.graphs["analyst"] = CypherLabelMap(
            nodes={"Place": place, "Vet": vet},
            relationships={**graph.relationships, "KEPT_BY": kept, "LISTED": listed},
        )
        reads.execute("INSERT INTO pg.public.places VALUES (10, 'Leeds')")

        async def walked(config: str) -> set[str]:
            rows = await world(
                "MATCH (p:Place {name: 'Leeds'}) "
                f"CALL apoc.path.spanningTree(p, {config}) YIELD path RETURN path"
            )
            return {"-".join(_named(p)) for (p,) in rows}

        # The place of id 10 is kept by the vet of id 10, who is ada.
        assert await walked("{}") == {"Leeds", "Leeds-ada"}
        one = "{relationshipFilter: 'LISTED>'}"
        assert await walked(one) == {"Leeds", "Leeds-ada"}
        with wildcards_within(frozenset({"maps"})):
            assert await walked("{}") == {"Leeds"}
            assert await walked("{relationshipFilter: 'KEPT_BY>'}") == {"Leeds", "Leeds-ada"}
