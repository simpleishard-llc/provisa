# Copyright (c) 2026 Kenneth Stott
# Canary: 4f1c8e2a-7b3d-4e9a-a6c5-2d8f0b1e7c93
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2448, REQ-2174: ``gds.graph.project`` takes the labels and relationship types a person made
in the graph session as it takes the model's: alone and beside the model's, in every form of the
projection (a name, a list, a map, an asterisk), each read as the caller reads it.

Each statement runs in the principal's real graph session (``test_gds_write_mode.Graph``): the
model holds pets (rex, fido, tom) and vets (ada, bo), each pet TREATED_BY its vet.
"""

# Requirements: REQ-2448, REQ-2174

from __future__ import annotations

import pytest

from provisa.api.errors import ApiError
from tests.unit.test_cypher_page_session import dbs, ended  # noqa: F401
from tests.unit.test_gds_write_mode import Graph, g  # noqa: F401

pytestmark = pytest.mark.asyncio(loop_scope="session")

#: The session's own: two stops, ada NEAR the first, the first NEAR the second.
_STOPS = (
    "MATCH (v:Vet {name: 'ada'}) "
    "CREATE (v)-[:NEAR]->(:Stop {name: 'a'})-[:NEAR]->(:Stop {name: 'b'})"
)


async def _counts(g: Graph, call: str) -> tuple[int, int]:  # noqa: F811
    (row,) = await g.run(f"{call} YIELD nodeCount, relationshipCount")
    return row["nodeCount"], row["relationshipCount"]


async def _names(g: Graph) -> dict[int, str]:  # noqa: F811
    """Each node's id to its name, the model's and the session's."""
    rows = await g.run("MATCH (n) WHERE n.name IS NOT NULL RETURN id(n) AS id, n.name AS name")
    return {r["id"]: r["name"] for r in rows}


# --- each form of the projection ----------------------------------------------------------------


@pytest.mark.parametrize(
    ("nodes", "relationships"),
    [
        ("'Stop'", "'NEAR'"),
        ("['Stop']", "['NEAR']"),
        ("{Stop: 'Stop'}", "{NEAR: 'NEAR'}"),
        ("{Halt: {label: 'Stop'}}", "{ROAD: {type: 'NEAR'}}"),
    ],
)
async def test_a_sessions_own_label_and_type_alone(g, nodes, relationships):  # noqa: F811
    await g.run(_STOPS)
    assert await _counts(g, f"CALL gds.graph.project('s', {nodes}, {relationships})") == (2, 1)


@pytest.mark.parametrize(
    ("nodes", "relationships"),
    [
        ("['Pet', 'Vet', 'Stop']", "['TREATED_BY', 'NEAR']"),
        (
            "{Pet: 'Pet', Vet: {label: 'Vet'}, Halt: {label: 'Stop'}}",
            "{TREATED_BY: 'TREATED_BY', ROAD: {type: 'NEAR'}}",
        ),
    ],
)
async def test_a_sessions_own_beside_the_models(g, nodes, relationships):  # noqa: F811
    """Three pets, two vets and two stops; three TREATED_BY and two NEAR, one from ada."""
    await g.run(_STOPS)
    assert await _counts(g, f"CALL gds.graph.project('s', {nodes}, {relationships})") == (7, 5)


async def test_the_asterisk_takes_the_sessions_own(g):  # noqa: F811
    await g.run(_STOPS)
    assert await _counts(g, "CALL gds.graph.project('s', '*', '*')") == (7, 5)


async def test_the_asterisk_takes_a_node_with_no_label(g):  # noqa: F811
    await g.run(_STOPS)
    await g.run("MATCH (s:Stop {name: 'b'}) CREATE (s)-[:NEAR]->({name: 'c'})")
    assert await _counts(g, "CALL gds.graph.project('s', '*', '*')") == (8, 6)
    assert await _counts(g, "CALL gds.graph.project('t', 'Stop', 'NEAR')") == (2, 1)


async def test_a_type_the_model_and_the_session_both_hold(g):  # noqa: F811
    """A TREATED_BY the session made from a stray of its own to ada, beside the model's three."""
    await g.run("MATCH (v:Vet {name: 'ada'}) CREATE (:Stray {name: 'max'})-[:TREATED_BY]->(v)")
    both = "CALL gds.graph.project('s', ['Pet', 'Vet', 'Stray'], 'TREATED_BY')"
    assert await _counts(g, both) == (6, 4)
    assert await _counts(g, "CALL gds.graph.project('m', ['Pet', 'Vet'], 'TREATED_BY')") == (5, 3)
    own = "CALL gds.graph.project('o', ['Stray', 'Vet'], 'TREATED_BY')"
    assert await _counts(g, own) == (3, 1)


async def test_a_models_type_from_a_node_with_no_label(g):  # noqa: F811
    """The session's TREATED_BY from a node of no label beside the model's three, each once."""
    await g.run("MATCH (v:Vet {name: 'ada'}) CREATE ({name: 'max'})-[:TREATED_BY]->(v)")
    assert await _counts(g, "CALL gds.graph.project('s', '*', '*')") == (6, 4)
    assert await _counts(g, "CALL gds.graph.project('m', ['Pet', 'Vet'], 'TREATED_BY')") == (5, 3)


async def test_a_models_type_from_a_label_the_session_gave_model_nodes(g):  # noqa: F811
    """rex and fido marked Good, and a Good of the session's own TREATED_BY ada: each of the four
    TREATED_BY once."""
    await g.run("MATCH (p:Pet) WHERE p.name IN ['rex', 'fido'] SET p:Good")
    await g.run("MATCH (v:Vet {name: 'ada'}) CREATE (:Good {name: 'max'})-[:TREATED_BY]->(v)")
    every = "CALL gds.graph.project('s', ['Pet', 'Vet', 'Good'], 'TREATED_BY')"
    assert await _counts(g, every) == (6, 4)
    good = "CALL gds.graph.project('g', ['Good', 'Vet'], 'TREATED_BY')"
    assert await _counts(g, good) == (5, 3)


async def test_two_relationships_between_two_nodes_are_two(g):  # noqa: F811
    await g.run(
        "CREATE (a:Stop {name: 'a'}), (b:Stop {name: 'b'}), (a)-[:NEAR]->(b), (a)-[:NEAR]->(b)"
    )
    assert await _counts(g, "CALL gds.graph.project('s', 'Stop', 'NEAR')") == (2, 2)


async def test_a_node_of_two_labels_is_one_node(g):  # noqa: F811
    await g.run("MATCH (v:Vet {name: 'ada'}) CREATE (v)-[:NEAR]->(:Stop:Shelter {name: 'yard'})")
    call = "CALL gds.graph.project('s', ['Vet', 'Stop', 'Shelter'], 'NEAR')"
    assert await _counts(g, call) == (3, 1)


async def test_a_label_given_to_a_model_node(g):  # noqa: F811
    """rex and fido marked Good keep their TREATED_BY to ada."""
    await g.run("MATCH (p:Pet) WHERE p.name IN ['rex', 'fido'] SET p:Good")
    call = "CALL gds.graph.project('s', ['Good', 'Vet'], 'TREATED_BY')"
    assert await _counts(g, call) == (4, 2)


@pytest.mark.parametrize(("orientation", "held"), [("UNDIRECTED", 2), ("REVERSE", 1)])
async def test_an_orientation_of_a_sessions_type(g, orientation, held):  # noqa: F811
    await g.run(_STOPS)
    call = f"CALL gds.graph.project('s', 'Stop', {{NEAR: {{orientation: '{orientation}'}}}})"
    assert await _counts(g, call) == (2, held)
    names = await _names(g)
    rows = await g.run(
        "CALL gds.bfs.stream('s', {sourceNode: $b}) YIELD nodeIds",
        b=next(i for i, n in names.items() if n == "b"),
    )
    assert [names[i] for i in rows[0]["nodeIds"]] == ["b", "a"]


# --- rights --------------------------------------------------------------------------------------


async def test_anothers_session_is_not_read(g):  # noqa: F811
    await g.run(_STOPS)
    with pytest.raises(ApiError) as caught:
        await g.run("CALL gds.graph.project('s', 'Stop', '*')", "bob")
    assert caught.value.code == "gds.unknown_label"
    with pytest.raises(ApiError) as caught:
        await g.run("CALL gds.graph.project('s', 'Vet', 'NEAR')", "bob")
    assert caught.value.code == "gds.unknown_relationship"


async def test_a_label_no_one_made_is_refused(g):  # noqa: F811
    await g.run(_STOPS)
    with pytest.raises(ApiError) as caught:
        await g.run("CALL gds.graph.project('s', ['Stop', 'Nowhere'], 'NEAR')")
    assert caught.value.code == "gds.unknown_label"


# --- one algorithm of each family -----------------------------------------------------------------

_MIXED = "CALL gds.graph.project('s', ['Pet', 'Vet', 'Stop'], ['TREATED_BY', 'NEAR'])"
_MIXED_CYPHER = (
    "CALL gds.graph.project.cypher('c', "
    "'MATCH (n:Pet) RETURN id(n) AS id UNION MATCH (n:Vet) RETURN id(n) AS id "
    "UNION MATCH (n:Stop) RETURN id(n) AS id', "
    "'MATCH (a:Pet)-[:TREATED_BY]->(b:Vet) RETURN id(a) AS source, id(b) AS target "
    "UNION ALL MATCH (a:Vet)-[:NEAR]->(b:Stop) RETURN id(a) AS source, id(b) AS target "
    "UNION ALL MATCH (a:Stop)-[:NEAR]->(b:Stop) RETURN id(a) AS source, id(b) AS target')"
)


async def _by_name(g: Graph, call: str, column: str) -> dict[str, object]:  # noqa: F811
    names = await _names(g)
    return {names[r["nodeId"]]: r[column] for r in await g.run(call)}


async def test_centrality(g):  # noqa: F811
    await g.run(_STOPS)
    await g.run(_MIXED)
    await g.run(_MIXED_CYPHER)
    native = await _by_name(g, "CALL gds.pageRank.stream('s')", "score")
    assert set(native) == {"rex", "fido", "tom", "ada", "bo", "a", "b"}
    assert native == pytest.approx(await _by_name(g, "CALL gds.pageRank.stream('c')", "score"))
    assert native["b"] > native["a"] > native["ada"] > native["rex"]


async def test_community(g):  # noqa: F811
    await g.run(_STOPS)
    await g.run(_MIXED)
    parts = await _by_name(g, "CALL gds.wcc.stream('s')", "componentId")
    assert parts["rex"] == parts["fido"] == parts["ada"] == parts["a"] == parts["b"]
    assert parts["tom"] == parts["bo"] != parts["a"]


async def test_similarity(g):  # noqa: F811
    """rex and fido share their one neighbour, ada; no other two nodes share one."""
    await g.run(_STOPS)
    await g.run(_MIXED)
    names = await _names(g)
    rows = await g.run("CALL gds.nodeSimilarity.stream('s')")
    alike = {(names[r["node1"]], names[r["node2"]]): r["similarity"] for r in rows}
    assert alike == {("rex", "fido"): 1.0, ("fido", "rex"): 1.0}


async def test_path_finding(g):  # noqa: F811
    await g.run(_STOPS)
    await g.run(_MIXED)
    names = await _names(g)
    ids = {n: i for i, n in names.items()}
    rows = await g.run(
        "CALL gds.shortestPath.dijkstra.stream('s', {sourceNode: $rex, targetNodes: $b}) "
        "YIELD nodeIds, totalCost",
        rex=ids["rex"],
        b=ids["b"],
    )
    assert [([names[i] for i in r["nodeIds"]], r["totalCost"]) for r in rows] == [
        (["rex", "ada", "a", "b"], 3.0)
    ]
