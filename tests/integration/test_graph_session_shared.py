# Copyright (c) 2026 Kenneth Stott
# Canary: 6b3e8d14-0f72-4c95-a8e1-2d7c5b90f436
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Integration: a principal's ephemeral graph session is one, whichever connection and worker a
statement reaches (REQ-2176).

A two-worker launch serves each request on a connection of its own, so its statements are spread
over both workers: every one of them sees the node the first made, the Cypher page reads the
session's label with its count, and clearing it ends it for every connection.
"""

# Requirements: REQ-350, REQ-2176, REQ-2448

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request

import pytest
import sqlalchemy as sa

from tests.integration.worker_boot_harness import WorkerBoot

pytestmark = [pytest.mark.integration]

_PG_HOST = os.environ.get("PG_HOST", "localhost")
_PG_PORT = int(os.environ.get("PG_PORT", "5432"))
_ROLE = "graph_user"


@pytest.fixture(scope="module")
def server():
    boot = WorkerBoot(
        2,
        pg_host=_PG_HOST,
        pg_port=_PG_PORT,
        per_worker_http=True,
        extra_config={
            "tables": [
                {
                    "source_id": "sales-pg",
                    "domain_id": "sales",
                    "schema": "public",
                    "table": "people",
                    "columns": [
                        {
                            "name": c,
                            "data_type": t,
                            "visible_to": [_ROLE],
                            "is_primary_key": c == "id",
                        }
                        for c, t in (("id", "integer"), ("name", "varchar"), ("boss_id", "integer"))
                    ],
                }
            ],
            # A model with a relationship: a hop of no one type reads every one of them beside
            # the session's.
            "relationships": [
                {
                    "id": "people-boss",
                    "source_table_id": "people",
                    "source_column": "boss_id",
                    "target_table_id": "people",
                    "target_column": "id",
                    "cardinality": "many-to-one",
                    "graphql_alias": "boss",
                }
            ],
            "roles": [
                {
                    "description": "Test role.",
                    "id": _ROLE,
                    "capabilities": ["query_development", "full_results", "catalog_read"],
                    # The gds procedures are meta commands granted to viewer, developer's parent.
                    "parents": ["developer", "data_writer"],
                    "domain_access": ["*"],
                }
            ],
        },
        env={"PROVISA_REDIRECT_ENABLED": "false"},
    )
    boot.create_database()
    try:
        engine = sa.create_engine(boot.url, isolation_level="AUTOCOMMIT")
        with engine.connect() as conn:
            conn.execute(
                sa.text(
                    "CREATE TABLE public.people (id integer PRIMARY KEY, name text, boss_id integer)"
                )
            )
            conn.execute(sa.text("INSERT INTO public.people VALUES (1, 'ann', NULL), (2, 'bo', 1)"))
        engine.dispose()
        boot.start()
        boot.wait_all_ready(timeout=300)
        yield boot
    finally:
        boot.cleanup()


def _call(boot, method: str, path: str, body: dict | None = None) -> tuple[int, dict]:
    """One request, on a connection of its own."""
    req = urllib.request.Request(
        f"http://127.0.0.1:{boot.ports['http']}{path}",
        data=None if body is None else json.dumps(body).encode(),
        headers={
            "Content-Type": "application/json",
            "x-provisa-role": _ROLE,
            "Connection": "close",
        },
        method=method,
    )
    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            return resp.status, json.loads(resp.read().decode())
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode())


def _cypher(boot, statement: str) -> tuple[int, dict]:
    return _call(boot, "POST", "/data/cypher", {"query": statement})


def test_every_connection_and_worker_sees_one_graph_and_a_clear_ends_it_for_all(server):
    status, made = _cypher(server, "CREATE (:Scratch {n: 1})")
    assert status == 200, made
    assert made["session_changed"] is True
    for _ in range(8):
        status, read = _cypher(server, "MATCH (s:Scratch) RETURN s.n AS n")
        assert status == 200, read
        assert [r["n"] if isinstance(r, dict) else r[0] for r in read["rows"]] == [1]
        assert "session_changed" not in read
    status, held = _call(server, "GET", "/data/cypher/session")
    assert status == 200, held
    assert held == {
        "labels": [{"label": "Scratch", "nodes": 1, "tagged_model_nodes": 0}],
        "types": [],
        "empty": False,
    }
    assert _call(server, "DELETE", "/data/cypher/session") == (200, {"cleared": True})
    for _ in range(4):
        status, held = _call(server, "GET", "/data/cypher/session")
        assert (status, held) == (200, {"labels": [], "types": [], "empty": True})


def _http_nodes(boot, statement: str) -> list[dict]:
    """Each row's nodes over HTTP: name -> (label, properties)."""
    status, read = _cypher(boot, statement)
    assert status == 200, read
    return [
        {k: (v["label"], v["properties"]) for k, v in row.items() if "startNode" not in v}
        for row in read["rows"]
    ]


def _bolt_nodes(boot, statement: str) -> list[dict]:
    """Each row's nodes over Bolt: name -> (label, properties)."""
    from neo4j import GraphDatabase
    from neo4j.graph import Node

    with GraphDatabase.driver(f"bolt://127.0.0.1:{boot.ports['bolt']}", auth=(_ROLE, "")) as driver:
        with driver.session() as session:
            return [
                {
                    k: (next(iter(v.labels)), dict(v.items()))
                    for k, v in record.items()
                    if isinstance(v, Node)
                }
                for record in session.run(statement)
            ]


@pytest.mark.parametrize("nodes", [_http_nodes, _bolt_nodes], ids=["http", "bolt"])
def test_a_node_has_the_same_properties_alone_and_at_the_end_of_a_relationship(server, nodes):
    gizmo = ("gizmo", {"name": "g", "x": 1, "z": 2})
    others = {("cog", "c"), ("sprocket", "s"), ("widget", "w")}
    try:
        nodes(
            server,
            "CREATE (g:gizmo {name: 'g', x: 1}), (:cog {name: 'c'})-[:CONNECTED_TO]->(g), "
            "(:sprocket {name: 's'})-[:CONNECTED_TO]->(g), "
            "(:widget {name: 'w'})-[:CONNECTED_TO]->(g)",
        )
        assert nodes(server, "MATCH (g:gizmo) SET g.z = 2 RETURN g") == [{"g": gizmo}]
        rows = nodes(server, "MATCH (g:gizmo)-[x]-(z) RETURN g, x, z")
        assert [r["g"] for r in rows] == [gizmo] * 3
        assert {(label, held["name"]) for label, held in (r["z"] for r in rows)} == others
        # And where the node read by its label is the relationship's start.
        rows = nodes(server, "MATCH (n:cog)-[x]-(y) RETURN n, x, y")
        assert rows == [{"n": ("cog", {"name": "c"}), "y": gizmo}]
    finally:
        for label in ("gizmo", "cog", "sprocket", "widget"):
            nodes(server, f"MATCH (n:{label}) DETACH DELETE n")


def _http_values(boot, statement: str) -> list[dict]:
    status, read = _cypher(boot, statement)
    assert status == 200, read
    return read["rows"]


def _bolt_values(boot, statement: str) -> list[dict]:
    from neo4j import GraphDatabase

    with GraphDatabase.driver(f"bolt://127.0.0.1:{boot.ports['bolt']}", auth=(_ROLE, "")) as driver:
        with driver.session() as session:
            return [dict(record) for record in session.run(statement)]


def _properties(node) -> dict:
    """A node's properties: a dict over HTTP, the driver's Node over Bolt."""
    return node["properties"] if isinstance(node, dict) else dict(node.items())


def _labels(node) -> set[str]:
    return {node["label"]} if isinstance(node, dict) else set(node.labels)


_STAR = [("MATCH (z:Star)-[x]->(g)", "ann"), ("MATCH (z:Star)-[x]-(g)", "ann")]
_STAR += [("MATCH (g)<-[x]-(z:Star)", "ann"), ("MATCH (z:Star)-[x:IS_BOSS]->(g)", "ann")]
_STAR += [("MATCH (z:Star) OPTIONAL MATCH (z)-[x]->(g)", "ann")]
_STAR += [("MATCH (z:Star) OPTIONAL MATCH (z)-[x:IS_BOSS]->(g)", "ann")]
_STAR += [("MATCH (z:Star)-[:IS_BOSS*1..2]->(g:People)", "ann")]


@pytest.mark.parametrize("values", [_http_values, _bolt_values], ids=["http", "bolt"])
def test_a_node_hops_from_a_label_the_session_adds_as_from_its_own(server, values):
    """A node has the relationships it has whichever of its labels names it (REQ-2176)."""
    try:
        values(server, "MATCH (p:People {id: 2}) SET p:Star")
        for walk, name in _STAR:
            read = f"{walk} RETURN z.name AS z, g.name AS g"
            assert values(server, read) == [{"z": "bo", "g": name}], walk
        ann = {"id": 1, "name": "ann"}
        bo = {"id": 2, "name": "bo"}
        for walk in ("(z:Star)-[x]-(g)", "(z:Star)-[x:IS_BOSS]->(g)"):
            (row,) = values(server, f"MATCH {walk} RETURN z, g")
            for node, held in ((row["z"], bo), (row["g"], ann)):
                found = _properties(node)
                assert {k: found.get(k) for k in held} == held, walk
            # A model node is answered as the model reads it (seam.answered), so the node is the one
            # its own label answers; labels() names the session's label too.
            own = values(server, f"MATCH {walk.replace('z:Star', 'z:People {id: 2}')} RETURN z, g")
            assert [_labels(row["z"]), _labels(row["g"])] == [
                _labels(own[0]["z"]),
                _labels(own[0]["g"]),
            ], walk
            ((named,),) = (
                r.values() for r in values(server, f"MATCH {walk} RETURN labels(z) AS l")
            )
            assert "Star" in named, walk
        # From the relationship's other end.
        values(server, "MATCH (p:Star) REMOVE p:Star")
        values(server, "MATCH (p:People {id: 1}) SET p:Star")
        for walk in (
            "MATCH (g)-[x]->(z:Star)",
            "MATCH (z:Star)<-[x:IS_BOSS]-(g)",
            "MATCH (z:Star)-[x]-(g)",
            "MATCH (g:People)-[:IS_BOSS*1..2]->(z:Star)",
        ):
            read = f"{walk} RETURN z.name AS z, g.name AS g"
            assert values(server, read) == [{"z": "ann", "g": "bo"}], walk
    finally:
        assert _call(server, "DELETE", "/data/cypher/session")[0] == 200


@pytest.mark.parametrize("values", [_http_values, _bolt_values], ids=["http", "bolt"])
def test_the_id_of_an_untyped_hops_end_is_the_nodes(server, values):
    try:
        values(server, "MATCH (p:People {id: 2}) SET p:Star")
        # The id of a node read by no label, which names its type beside its key.
        any_node = "MATCH (n) WHERE n.name IN ['ann', 'bo'] RETURN n.name AS n, id(n) AS i"
        ids = {r["n"]: r["i"] for r in values(server, any_node)}
        for walk in ("(a:Star)-[x]-(b)", "(a:People {id: 2})-[x]->(b)", "(a)-[x]->(b)"):
            read = f"MATCH {walk} RETURN id(a) AS a, id(b) AS b"
            # The role holds catalog_read, so over HTTP a hop of no label and no type reads the
            # catalog's relationships too (REQ-1132); a Bolt home database is the business view.
            own = [r for r in values(server, read) if not r["a"].startswith("Meta:")]
            assert own == [{"a": ids["bo"], "b": ids["ann"]}], walk
    finally:
        assert _call(server, "DELETE", "/data/cypher/session")[0] == 200


def _rows(boot, statement: str) -> list[dict]:
    status, answer = _cypher(boot, statement)
    assert status == 200, answer
    return [
        r if isinstance(r, dict) else dict(zip(answer["columns"], r, strict=True))
        for r in answer["rows"]
    ]


def test_a_projection_is_held_for_every_worker_and_a_clear_ends_it(server):
    """REQ-2448: what one worker projects every worker reads, and the session's end is its end."""
    (made,) = _rows(
        server,
        "CALL gds.graph.project.cypher('people', 'MATCH (p:People) RETURN id(p) AS id', "
        "'MATCH (p:People) WHERE false RETURN id(p) AS source, id(p) AS target')",
    )
    assert (made["graphName"], made["nodeCount"]) == ("people", 2)
    for _ in range(8):
        (listed,) = _rows(server, "CALL gds.graph.list()")
        assert listed["graphName"] == "people"
        assert isinstance(listed["schema"], dict)
        ranked = _rows(
            server,
            "CALL gds.pageRank.stream('people') YIELD nodeId, score "
            "RETURN gds.util.asNode(nodeId).name AS name, nodeId, score ORDER BY name",
        )
        assert [r["name"] for r in ranked] == ["ann", "bo"]
        assert [r["score"] for r in ranked] == pytest.approx([0.15, 0.15])
        assert all(type(r["nodeId"]) is int for r in ranked)
    assert _call(server, "DELETE", "/data/cypher/session") == (200, {"cleared": True})
    for _ in range(8):
        assert _rows(server, "CALL gds.graph.list()") == []


def test_a_sessions_own_node_is_projected_and_found_by_its_id(server):
    """REQ-2448: a node of the graph session itself has an id no model node has."""
    status, made = _cypher(server, "CREATE (:Scratch {n: 7})")
    assert status == 200, made
    try:
        _rows(
            server,
            "CALL gds.graph.project.cypher('notes', 'MATCH (s:Scratch) RETURN id(s) AS id', "
            "'MATCH (s:Scratch) WHERE false RETURN id(s) AS source, id(s) AS target')",
        )
        (row,) = _rows(
            server,
            "CALL gds.wcc.stream('notes') YIELD nodeId "
            "RETURN nodeId, gds.util.asNode(nodeId).n AS n",
        )
        assert row["nodeId"] < 0
        assert row["n"] == 7
    finally:
        assert _call(server, "DELETE", "/data/cypher/session") == (200, {"cleared": True})


def test_a_node_id_is_the_id_a_neo4j_driver_reads_on_the_node(server):
    """REQ-2448: nodeId, gds.util.asNode(nodeId) and the node a MATCH answers are one id over Bolt,
    for a model node and for a node of the graph session."""
    from neo4j import GraphDatabase

    with GraphDatabase.driver(
        f"bolt://127.0.0.1:{server.ports['bolt']}", auth=(_ROLE, "")
    ) as driver:
        with driver.session() as session:
            try:
                session.run("CREATE (:Scratch {n: 7})").consume()
                for name, label, count in (("people", "People", 2), ("notes", "Scratch", 1)):
                    session.run(
                        f"CALL gds.graph.project.cypher('{name}', "
                        f"'MATCH (p:{label}) RETURN id(p) AS id', "
                        f"'MATCH (p:{label}) WHERE false RETURN id(p) AS source, id(p) AS target')"
                    ).consume()
                    found = session.run(
                        f"CALL gds.pageRank.stream('{name}') YIELD nodeId "
                        "RETURN nodeId, gds.util.asNode(nodeId) AS n"
                    )
                    nodes = {r["nodeId"]: r["n"] for r in found}
                    read = {r["p"].id: r["p"] for r in session.run(f"MATCH (p:{label}) RETURN p")}
                    assert len(nodes) == count
                    assert nodes.keys() == read.keys() == {n.id for n in nodes.values()}
                    for node_id, node in nodes.items():
                        assert node.labels == read[node_id].labels
                        assert dict(node) == dict(read[node_id])
            finally:
                assert _call(server, "DELETE", "/data/cypher/session") == (200, {"cleared": True})
