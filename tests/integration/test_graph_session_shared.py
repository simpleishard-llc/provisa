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

# Requirements: REQ-350, REQ-394, REQ-2176, REQ-2448

from __future__ import annotations

import json
import os
import statistics
import time
import urllib.error
import urllib.request
import warnings
from collections.abc import Callable
from functools import partial

import pytest
import sqlalchemy as sa

from tests.helpers import config_write_grants
from tests.integration.worker_boot_harness import WorkerBoot

pytestmark = [pytest.mark.integration]

_PG_HOST = os.environ.get("PG_HOST", "localhost")
_PG_PORT = int(os.environ.get("PG_PORT", "5432"))
_ROLE = "graph_user"
_READER = "graph_reader"
#: Enough rows that a read of the whole table is told from a read of one row by its key.
_EVENTS = 200_000


def _table(name: str, keys: tuple[str, ...], *columns: tuple[str, str]) -> dict:
    return {
        "source_id": "sales-pg",
        "domain_id": "sales",
        "schema": "public",
        "table": name,
        "columns": [
            {"name": c, "data_type": t, "visible_to": [_ROLE], "is_primary_key": c in keys}
            for c, t in columns
        ],
    }


def _written_table(name: str, keys: tuple[str, ...], *columns: tuple[str, str]) -> dict:
    """A table one role writes, and another reads with no grant to write it (REQ-2074)."""
    table = _table(name, keys, *columns)
    for column in table["columns"]:
        column["visible_to"] = [_ROLE, _READER]
    return {**table, "write_grants": config_write_grants([_ROLE], [c for c, _t in columns])}


@pytest.fixture(scope="module")
def server():
    boot = WorkerBoot(
        2,
        pg_host=_PG_HOST,
        pg_port=_PG_PORT,
        per_worker_http=True,
        extra_config={
            "tables": [
                _table(
                    "people",
                    ("id",),
                    ("id", "integer"),
                    ("name", "varchar"),
                    ("boss_id", "integer"),
                ),
                # REQ-394: a key of each form a node can have, the first in a large table.
                _table("events", ("id",), ("id", "integer"), ("name", "varchar")),
                _written_table(
                    "tasks", ("id",), ("id", "integer"), ("name", "varchar"), ("n", "integer")
                ),
                _written_table(
                    "shifts",
                    ("hall", "day"),
                    ("hall", "varchar"),
                    ("day", "integer"),
                    ("name", "varchar"),
                ),
                _table("codes", ("code",), ("code", "varchar"), ("name", "varchar")),
                _table(
                    "seats",
                    ("hall", "seat"),
                    ("hall", "varchar"),
                    ("seat", "integer"),
                    ("name", "varchar"),
                ),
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
                    "capabilities": ["query_development", "full_results", "catalog_read", "write"],
                    # The gds procedures are meta commands granted to viewer, developer's parent.
                    "parents": ["developer", "data_writer"],
                    "domain_access": ["*"],
                },
                {
                    "description": "Reads and writes nothing.",
                    "id": _READER,
                    "capabilities": ["query_development", "full_results", "catalog_read"],
                    "parents": ["developer", "data_writer"],
                    "domain_access": ["*"],
                },
            ],
            # REQ-041: a row the writer may not see is a row it may not write.
            "rls_rules": [
                {
                    "description": "Test rule.",
                    "table_id": "tasks",
                    "role_id": _ROLE,
                    "filter": "name <> 'hidden'",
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
            for statement in (
                "CREATE TABLE public.events (id integer PRIMARY KEY, name text)",
                f"INSERT INTO public.events SELECT i, 'e' || i FROM generate_series(1, {_EVENTS}) i",
                "ANALYZE public.events",
                "CREATE TABLE public.tasks (id integer PRIMARY KEY, name text, n integer)",
                "CREATE TABLE public.shifts (hall text, day integer, name text, "
                "PRIMARY KEY (hall, day))",
                "CREATE TABLE public.codes (code text PRIMARY KEY, name text)",
                "INSERT INTO public.codes VALUES ('a|1', 'first'), ('7', 'seven')",
                "CREATE TABLE public.seats (hall text, seat integer, name text, "
                "PRIMARY KEY (hall, seat))",
                "INSERT INTO public.seats VALUES ('x|y', 1, 'one'), ('x|y', 2, 'two')",
            ):
                conn.execute(sa.text(statement))
        engine.dispose()
        boot.start()
        boot.wait_all_ready(timeout=300)
        yield boot
    finally:
        boot.cleanup()


def _call(
    boot, method: str, path: str, body: dict | None = None, role: str = _ROLE
) -> tuple[int, dict]:
    """One request, on a connection of its own."""
    req = urllib.request.Request(
        f"http://127.0.0.1:{boot.ports['http']}{path}",
        data=None if body is None else json.dumps(body).encode(),
        headers={
            "Content-Type": "application/json",
            "x-provisa-role": role,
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
        "statements": 1,
        "empty": False,
    }
    assert _call(server, "DELETE", "/data/cypher/session") == (200, {"cleared": True})
    for _ in range(4):
        status, held = _call(server, "GET", "/data/cypher/session")
        assert (status, held) == (
            200,
            {"labels": [], "types": [], "statements": 0, "empty": True},
        )


def _script(boot) -> str:
    req = urllib.request.Request(
        f"http://127.0.0.1:{boot.ports['http']}/data/cypher/session/script",
        headers={"x-provisa-role": _ROLE},
    )
    with urllib.request.urlopen(req, timeout=60) as resp:
        return resp.read().decode()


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


def _http_fails(boot, statement: str) -> None:
    # Refused by the engine as it read the RETURN, so after the writes landed.
    status, answer = _cypher(boot, statement)
    assert (status, answer["code"]) == (400, "cypher.engine_refused"), answer


def _bolt_fails(boot, statement: str) -> None:
    from neo4j.exceptions import Neo4jError

    with pytest.raises(Neo4jError):
        _bolt_values(boot, statement)


@pytest.mark.parametrize("fails", [_http_fails, _bolt_fails], ids=["http", "bolt"])
def test_a_merge_whose_return_fails_leaves_the_session_as_its_script_builds_it(server, fails):
    """REQ-2176, amended 2026-12-25: every worker reads the session as it was."""
    merge = (
        "MATCH (p:People) MERGE (c:Carer {{name: 'eve'}}) MERGE (p)-[:CARED_FOR_BY]->(c) "
        "RETURN {} AS day"
    )
    kept = merge.format("p.name")
    empty = {"labels": [], "types": [], "statements": 0, "empty": True}
    # The session is the principal's, so it holds the labels the tests before this one wrote.
    assert _call(server, "DELETE", "/data/cypher/session")[0] == 200
    try:
        fails(server, merge.format("date(p.name)"))
        for _ in range(4):
            assert _call(server, "GET", "/data/cypher/session") == (200, empty)
        assert _script(server) == ""
        assert _cypher(server, kept)[0] == 200
        # On a session that holds something, a statement that fails leaves that and no more.
        fails(
            server,
            "MATCH (c:Carer) SET c.n = 1 SET c:Seen WITH c MATCH (p:People)-[r:CARED_FOR_BY]->(c) "
            "DELETE r RETURN date(c.name) AS day",
        )
        status, held = _call(server, "GET", "/data/cypher/session")
        assert (status, held) == (
            200,
            {
                "labels": [{"label": "Carer", "nodes": 1, "tagged_model_nodes": 0}],
                "types": [{"type": "CARED_FOR_BY", "relationships": 2}],
                "statements": 1,
                "empty": False,
            },
        )
        script = _script(server)
        assert script == f"{kept};\n"
        assert _call(server, "DELETE", "/data/cypher/session")[0] == 200
        assert _cypher(server, script)[0] == 200
        assert _call(server, "GET", "/data/cypher/session") == (200, held)
    finally:
        _call(server, "DELETE", "/data/cypher/session")


def _http_values(boot, statement: str) -> list[dict]:
    status, read = _cypher(boot, statement)
    # As text, so pytest shows the whole answer (its SQL) rather than a shortened repr.
    assert status == 200, json.dumps(read)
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
        # REQ-394: the id of a node read by no label is its number, as at a hop's end.
        any_node = "MATCH (n) WHERE n.name IN ['ann', 'bo'] RETURN n.name AS n, id(n) AS i"
        ids = {r["n"]: r["i"] for r in values(server, any_node)}
        ((held,),) = (r.values() for r in values(server, "MATCH (p:Star) RETURN labels(p) AS l"))
        assert "Star" in held, held
        for walk in ("(a:Star)-[x]-(b)", "(a:People {id: 2})-[x]->(b)", "(a)-[x]->(b)"):
            read = f"MATCH {walk} RETURN id(a) AS a, id(b) AS b, labels(a) AS of"
            # The role holds catalog_read, so over HTTP a hop of no label and no type reads the
            # catalog's relationships too (REQ-1132); a Bolt home database is the business view.
            read_rows = values(server, read)
            assert all(type(r[k]) is int for r in read_rows for k in ("a", "b")), read_rows
            own = [r for r in read_rows if values is _bolt_values or r["a"] in ids.values()]
            # REQ-2176: the end of a hop of no type has every label the session holds for it.
            assert [{**r, "of": sorted(r["of"])} for r in own] == [
                {"a": ids["bo"], "b": ids["ann"], "of": sorted(held)}
            ], (walk, read_rows)
    finally:
        assert _call(server, "DELETE", "/data/cypher/session")[0] == 200


def _rows(boot, statement: str) -> list[dict]:
    status, answer = _cypher(boot, statement)
    assert status == 200, answer
    return _dicts(answer)


def _dicts(answer: dict) -> list[dict]:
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


def test_a_projection_is_of_the_rows_its_caller_reads_and_a_drop_ends_it_on_every_worker(server):
    """REQ-2448: a projection's read goes through the pipeline as columns, row rules and all, and
    no worker serves its own copy of one another worker dropped."""

    def run(statement: str, role: str = _ROLE) -> list[dict]:
        status, answer = _call(server, "POST", "/data/cypher", {"query": statement}, role)
        assert status == 200, answer
        return _dicts(answer)

    engine = sa.create_engine(server.url, isolation_level="AUTOCOMMIT")
    project = (
        "CALL gds.graph.project.cypher('jobs', "
        "'MATCH (t:Tasks) WHERE t.id > 900 RETURN id(t) AS id, t.n AS n, t.name AS name', "
        "'MATCH (t:Tasks) WHERE t.id > 900 "
        "RETURN id(t) AS source, id(t) AS target, t.name AS type') "
        "YIELD nodeCount, relationshipCount RETURN nodeCount, relationshipCount"
    )
    rows = "(901, 'a', 3), (902, 'hidden', 4), (903, 'b', NULL)"
    with engine.connect() as conn:
        conn.execute(sa.text(f"INSERT INTO public.tasks VALUES {rows}"))
    try:
        for role, nodes, types in ((_ROLE, 2, {"a", "b"}), (_READER, 3, {"a", "b", "hidden"})):
            assert run(project, role) == [{"nodeCount": nodes, "relationshipCount": nodes}]
            for _ in range(8):  # each worker reads it, and keeps a copy
                (held,) = run("CALL gds.graph.list('jobs')", role)
                assert set(held["schema"]["relationships"]) == types
                assert held["schema"]["nodes"]["__ALL__"]["n"] == "Integer"
                ranked = run("CALL gds.degree.stream('jobs')", role)
                assert [r["score"] for r in ranked] == [1.0] * nodes
            run("CALL gds.graph.drop('jobs')", role)
            for _ in range(8):
                call = {"query": "CALL gds.degree.stream('jobs')"}
                status, gone = _call(server, "POST", "/data/cypher", call, role)
                assert (status, "jobs" in json.dumps(gone)) == (404, True), gone
        (made,) = run("CALL gds.graph.project('boss', 'Sales:People', '*')")
        assert [made[k] for k in ("nodeCount", "relationshipCount")] == [2, 1]
    finally:
        with engine.connect() as conn:
            conn.execute(sa.text("DELETE FROM public.tasks WHERE id > 900"))
        engine.dispose()
        for role in (_ROLE, _READER):
            assert _call(server, "DELETE", "/data/cypher/session", role=role)[0] == 200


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


def _bolt_rows(boot, statement: str, **params) -> list[dict]:
    from neo4j import GraphDatabase

    with GraphDatabase.driver(f"bolt://127.0.0.1:{boot.ports['bolt']}", auth=(_ROLE, "")) as driver:
        with driver.session() as session:
            return [r.data() for r in session.run(statement, params)]


@pytest.mark.parametrize(
    ("label", "name"),
    [("People", "bo"), ("Codes", "first"), ("Codes", "seven"), ("Seats", "one"), ("Seats", "two")],
)
def test_a_node_is_found_by_its_id_over_http_and_bolt(server, label, name):
    """REQ-394: id(n) is one number on every worker and over both, for a key that is an integer, a
    text or several columns, and it finds that node alone."""
    asked = f"MATCH (n:{label}) WHERE n.name = '{name}' RETURN id(n) AS id"
    ids = {_rows(server, asked)[0]["id"] for _ in range(4)}
    ids |= {_bolt_rows(server, asked)[0]["id"] for _ in range(4)}
    (node_id,) = ids
    assert type(node_id) is int
    for found in (f"id(n) = {node_id}", f"id(n) IN [{node_id}, 999999999]"):
        read = f"MATCH (n:{label}) WHERE {found} RETURN n.name AS name"
        assert _rows(server, read) == [{"name": name}] == _bolt_rows(server, read)
    ordered = f"MATCH (n:{label}) RETURN id(n) AS id ORDER BY id(n) DESC"
    numbers = [r["id"] for r in _rows(server, ordered)]
    assert numbers == sorted(numbers, reverse=True) and node_id in numbers
    assert numbers == [r["id"] for r in _bolt_rows(server, ordered)]


def _read_of_events(engine, runs: list[Callable[[], None]]) -> tuple[int, float]:
    """The rows PostgreSQL counts as read of ``events``, by a scan or by its key, while ``runs``
    ran, and the median seconds of one. A connection's counts are added by its next statement a
    second or more after the last were, so the runs are a second apart, and the last ones of a
    connection may be left out: a scan is told by its size, not by an exact count."""
    counted = sa.text(
        "SELECT seq_tup_read + coalesce(idx_tup_fetch, 0) FROM pg_stat_user_tables "
        "WHERE schemaname = 'public' AND relname = 'events'"
    )

    def now() -> int:
        with engine.connect() as conn:
            return conn.execute(counted).scalar_one()

    before, took = now(), []
    for run in runs:
        started = time.monotonic()
        run()
        took.append(time.monotonic() - started)
        time.sleep(1.2)
    return now() - before, statistics.median(took)


def test_a_node_of_a_large_table_is_read_by_its_key_and_registers_no_other(server):
    """REQ-394: MATCH (n) WHERE id(n) = $p asks the table for the node's key, as WHERE n.id = $k
    does: it does not scan the table, and gives no other node a number."""
    engine = sa.create_engine(server.url, isolation_level="AUTOCOMMIT")
    try:
        with engine.connect() as conn:
            (schema,) = conn.execute(
                sa.text(
                    "SELECT table_schema FROM information_schema.tables "
                    "WHERE table_name = 'node_ids'"
                )
            ).scalars()

        def registered() -> int:
            with engine.connect() as conn:
                return conn.execute(
                    sa.text(
                        f"SELECT count(*) FROM \"{schema}\".node_ids WHERE label LIKE '%Events'"
                    )
                ).scalar_one()

        keys = [_EVENTS - 7 * i for i in range(16)]
        ids: dict[int, int] = {}

        def by_key(key: int) -> None:
            # The name too: a key alone is answered by the index, and no row of the table read.
            read = f"MATCH (n:Events) WHERE n.id = {key} RETURN id(n) AS id, n.name AS name"
            (row,) = _rows(server, read)
            ids[key] = row["id"]

        def by_id(key: int) -> None:
            read = f"MATCH (n:Events) WHERE id(n) = {ids[key]} RETURN n.name AS name"
            assert _rows(server, read) == [{"name": f"e{key}"}]

        # What the module's earlier reads of every table read of this one is counted when their
        # connections have been idle ten seconds, which is before this test's own reads.
        time.sleep(11)
        key_rows, key_s = _read_of_events(engine, [partial(by_key, k) for k in keys])
        assert registered() == len(keys)
        id_rows, id_s = _read_of_events(engine, [partial(by_id, k) for k in keys])
        warnings.warn(  # the measurement, in the summary of a run that passes
            f"{len(keys)} reads of one of {_EVENTS} events: by key {key_rows} rows read, median "
            f"{key_s:.3f}s; by id(n) {id_rows} rows read, median {id_s:.3f}s",
            stacklevel=1,
        )
        assert 0 < key_rows < 1000 and 0 < id_rows < 1000
        assert registered() == len(keys)
        assert _rows(server, "MATCH (n:Events) WHERE id(n) = 999999999 RETURN n") == []
        assert registered() == len(keys)
    finally:
        engine.dispose()


@pytest.mark.parametrize("rows", [_rows, _bolt_rows], ids=["http", "bolt"])
def test_a_sessions_own_node_is_found_and_written_by_its_id(server, rows):
    """REQ-394: id(n) of a node the graph session made is the id the node carries, its number in
    the session negated, and finds it for a read and for a write."""
    try:
        (made,) = rows(server, "CREATE (s:Scratch {n: 7}) RETURN id(s) AS id, s.n AS n")
        node_id = made["id"]
        assert type(node_id) is int and node_id < 0 and made["n"] == 7
        for found in (
            f"id(s) = {node_id}",
            f"id(s) IN [{node_id}]",
            f"id(s) IN [{node_id}, 999999999]",
        ):
            read = f"MATCH (s:Scratch) WHERE {found} RETURN id(s) AS id, s.n AS n"
            assert rows(server, read) == [made], found
            assert rows(server, read.replace("(s:Scratch)", "(s)")) == [made], found
        # With no label, a session's node and a model's are each found by its own number.
        (bo,) = rows(server, "MATCH (p:People) WHERE p.name = 'bo' RETURN id(p) AS id")
        both = rows(server, f"MATCH (s) WHERE id(s) IN [{node_id}, {bo['id']}] RETURN id(s) AS id")
        assert sorted(r["id"] for r in both) == [node_id, bo["id"]]
        (node,) = _rows(server, "MATCH (s:Scratch) RETURN s")
        assert node["s"]["id"] == node_id
        write = (
            f"MATCH (s:Scratch) WHERE id(s) = {node_id} SET s.n = 8 RETURN id(s) AS id, s.n AS n"
        )
        assert rows(server, write) == [{"id": node_id, "n": 8}]
        other = f"MATCH (s:Scratch) WHERE id(s) = {node_id - 100} SET s.n = 9 RETURN s.n AS n"
        assert rows(server, other) == []
        assert rows(server, "MATCH (s:Scratch) RETURN s.n AS n") == [{"n": 8}]
    finally:
        assert _call(server, "DELETE", "/data/cypher/session") == (200, {"cleared": True})


def test_an_id_given_as_a_parameter_finds_the_node_over_http_and_bolt(server):
    """REQ-394: WHERE id(n) = $p and IN $ps, for a session's own node and a model's."""
    try:
        status, made = _cypher(server, "CREATE (:Scratch {n: 7})")
        assert status == 200, made
        for label in ("Scratch", "Seats"):
            held = _rows(server, f"MATCH (n:{label}) RETURN id(n) AS id ORDER BY id(n)")
            first = held[0]["id"]
            for found, params in (("= $p", {"p": first}), ("IN $p", {"p": [first]})):
                read = f"MATCH (n:{label}) WHERE id(n) {found} RETURN id(n) AS id"
                status, answer = _call(
                    server, "POST", "/data/cypher", {"query": read, "variables": params}
                )
                assert (status, answer["rows"]) == (200, [{"id": first}]), answer
                assert _bolt_rows(server, read, **params) == [{"id": first}]
    finally:
        assert _call(server, "DELETE", "/data/cypher/session") == (200, {"cleared": True})


@pytest.mark.parametrize("rows", [_rows, _bolt_rows], ids=["http", "bolt"])
def test_the_nodes_a_list_of_ids_is(server, rows):
    """REQ-2448: gds.util.asNodes gives the nodes of its ids in the list's order, of any label,
    leaving out an id that is no node."""
    try:
        rows(server, "CREATE (:Scratch {name: 'own'})")
        ids = {
            name: rows(server, f"MATCH (n:{label}) WHERE n.name = '{name}' RETURN id(n) AS id")[0][
                "id"
            ]
            for label, name in (("People", "bo"), ("Seats", "one"), ("Scratch", "own"))
        }
        asked = f"[{ids['own']}, 999999999, {ids['one']}, {ids['bo']}]"
        read = f"RETURN [n IN gds.util.asNodes({asked}) | n.name] AS names"
        assert rows(server, read) == [{"names": ["own", "one", "bo"]}]
        read = f"RETURN size(gds.util.asNodes({asked})) AS n, gds.util.asNodes([999999999]) AS none"
        assert rows(server, read) == [{"n": 3, "none": []}]
        rows(
            server,
            "CALL gds.graph.project.cypher('all', 'MATCH (p:People) RETURN id(p) AS id', "
            "'MATCH (p:People) WHERE false RETURN id(p) AS source, id(p) AS target')",
        )
        read = (
            "CALL gds.pageRank.stream('all') YIELD nodeId "
            "RETURN [n IN gds.util.asNodes(collect(nodeId)) | n.name] AS names"
        )
        ((names,),) = [list(r.values()) for r in rows(server, read)]
        assert sorted(names) == ["ann", "bo"]
        # An id a statement matches is the same node.
        read = "MATCH (p:People) RETURN gds.util.asNode(id(p)).name AS a, p.name AS b"
        assert all(r["a"] == r["b"] for r in rows(server, read))
        held = _call(server, "GET", "/data/cypher/session")[1]
        assert held["empty"] is False
        # A raw key is refused by name: it may be another node's id.
        status, refused = _cypher(
            server,
            "CALL gds.graph.project.cypher('raw', 'MATCH (p:People) RETURN p.id AS id', "
            "'MATCH (p:People) WHERE false RETURN id(p) AS source, id(p) AS target')",
        )
        assert status == 400 and "id(n)" in json.dumps(refused), refused
    finally:
        assert _call(server, "DELETE", "/data/cypher/session") == (200, {"cleared": True})


def _walked(path) -> tuple[list[str], list[tuple[str, str]]]:
    """A path's nodes, and the ends of each relationship as the graph holds it, by name: HTTP's
    ``{nodes, edges}`` or the driver's Path."""
    if isinstance(path, dict):
        nodes = [n["properties"]["name"] for n in path["nodes"]]
        ends = [
            (e["startNode"]["properties"]["name"], e["endNode"]["properties"]["name"])
            for e in path["edges"]
        ]
        return nodes, ends
    nodes = [n["name"] for n in path.nodes]
    return nodes, [(r.start_node["name"], r.end_node["name"]) for r in path.relationships]


@pytest.mark.parametrize("values", [_http_values, _bolt_values], ids=["http", "bolt"])
def test_a_path_column_is_a_path(server, values):
    """REQ-2448: over a graph of the session's own, and over the tables' relationships, each path
    a procedure answers is one to the client, also where it is walked against a relationship."""
    ends = "MATCH (a:Stop {name: 'a'}), (c:Stop {name: 'c'}) "
    try:
        values(
            server,
            "CREATE (a:Stop {name: 'a'})-[:ROAD {dist: 1.5}]->(b:Stop {name: 'b'}), "
            "(b)-[:ROAD {dist: 2.0}]->(c:Stop {name: 'c'}), (a)-[:ROAD {dist: 9.0}]->(c)",
        )
        values(
            server,
            "CALL gds.graph.project.cypher('stops', 'MATCH (n:Stop) RETURN id(n) AS id', "
            "'MATCH (a:Stop)-[:ROAD]->(b:Stop) RETURN id(a) AS source, id(b) AS target')",
        )
        ((path, cost),) = [
            tuple(r.values())
            for r in values(
                server,
                f"{ends} CALL gds.shortestPath.dijkstra.stream('stops', "
                "{sourceNode: a, targetNodes: c}) YIELD path, totalCost RETURN path, totalCost",
            )
        ]
        assert (_walked(path), cost) == ((["a", "c"], [("a", "c")]), 1.0)
        ((path, weight),) = [
            tuple(r.values())
            for r in values(
                server,
                f"{ends} CALL apoc.algo.dijkstra(c, a, '<ROAD', 'dist') YIELD path, weight "
                "RETURN path, weight",
            )
        ]
        assert (_walked(path), weight) == ((["c", "b", "a"], [("b", "c"), ("a", "b")]), 3.5)
        # The nodes a WITH lists as the targets, and the nodes of the ids the answer names.
        ((names, path),) = [
            tuple(r.values())
            for r in values(
                server,
                "MATCH (a:Stop {name: 'a'}), (b:Stop {name: 'b'}), (c:Stop {name: 'c'}) "
                "WITH a, [b, c] AS targets CALL gds.bfs.stream('stops', "
                "{sourceNode: a, targetNodes: targets, maxDepth: 1}) YIELD nodeIds, path "
                "RETURN [i IN nodeIds | gds.util.asNode(i).name] AS names, path",
            )
        ]
        # The search ends at the first of its targets, b or c as the projection holds them.
        assert names == _walked(path)[0] == ["a", names[-1]] and names[-1] in ("b", "c")
        # A call that is the whole statement, given the node by its id.
        ((start,),) = [
            tuple(r.values()) for r in values(server, "MATCH (b:Stop {name: 'b'}) RETURN id(b)")
        ]
        ((path,),) = [
            tuple(r.values())
            for r in values(
                server, f"CALL gds.dfs.stream('stops', {{sourceNode: {start}}}) YIELD path"
            )
        ]
        assert _walked(path) == (["b", "c"], [("b", "c")])
        # bo's boss is ann: the relationship a foreign key gives, from either end.
        for source, other in (("bo", "ann"), ("ann", "bo")):
            read = (
                f"MATCH (p:People {{name: '{source}'}}) CALL apoc.path.spanningTree(p, "
                "{minLevel: 1}) YIELD path RETURN path"
            )
            ((path,),) = [tuple(r.values()) for r in values(server, read)]
            assert _walked(path) == ([source, other], [("bo", "ann")])
    finally:
        assert _call(server, "DELETE", "/data/cypher/session") == (200, {"cleared": True})


def _script(boot) -> str:
    """The graph session's downloaded script (REQ-2446)."""
    req = urllib.request.Request(
        f"http://127.0.0.1:{boot.ports['http']}/data/cypher/session/script",
        headers={"x-provisa-role": _ROLE, "Connection": "close"},
    )
    with urllib.request.urlopen(req, timeout=120) as resp:
        return resp.read().decode()


@pytest.mark.parametrize("rows", [_rows, _bolt_rows], ids=["http", "bolt"])
def test_a_projection_reads_the_nodes_of_any_of_its_labels(server, rows):
    """REQ-347: a model label beside a session's own names the nodes of both, however written."""
    relationships = (
        "MATCH (a:People)-[:IS_BOSS]->(b:People) RETURN id(a) AS source, id(b) AS target"
    )
    try:
        rows(server, "CREATE (:Scratch {n: 7})")
        for i, nodes in enumerate(
            ("(n) WHERE n:People OR n:Scratch", "(n:People|Scratch)", "(n:Scratch|People)")
        ):
            (made,) = rows(
                server,
                f"CALL gds.graph.project.cypher('either{i}', 'MATCH {nodes} RETURN id(n) AS id', "
                f"'{relationships}') YIELD nodeCount",
            )
            assert made == {"nodeCount": 3}, nodes
    finally:
        assert _call(server, "DELETE", "/data/cypher/session") == (200, {"cleared": True})


@pytest.mark.parametrize("rows", [_rows, _bolt_rows], ids=["http", "bolt"])
def test_a_score_is_written_on_the_nodes_of_the_session(server, rows):
    """REQ-2448: gds.pageRank.write sets a property on model nodes and the session's own, each held
    in the session: read back on every worker, in its script, replayed by it, gone at a clear."""
    from provisa.cypher.parser import split_cypher_statements

    read = "MATCH (p:People) RETURN p.name AS name, p.score AS score ORDER BY score DESC, name"
    scored = [("ann", pytest.approx(0.2775)), ("bo", pytest.approx(0.15))]
    try:
        rows(server, "CREATE (:Scratch {n: 7})")
        rows(
            server,
            "CALL gds.graph.project.cypher('ranked', "
            "'MATCH (n:People) RETURN id(n) AS id UNION MATCH (n:Scratch) RETURN id(n) AS id', "
            "'MATCH (a:People)-[:IS_BOSS]->(b:People) RETURN id(a) AS source, id(b) AS target')",
        )
        (row,) = rows(server, "CALL gds.pageRank.write('ranked', {writeProperty: 'score'})")
        assert row["nodePropertiesWritten"] == 3 and row["didConverge"] is True
        assert row["configuration"]["writeProperty"] == "score"
        (row,) = rows(
            server,
            "CALL gds.wcc.write('ranked', {writeProperty: 'part', minComponentSize: 2}) "
            "YIELD nodePropertiesWritten, componentCount",
        )
        assert row == {"nodePropertiesWritten": 2, "componentCount": 2}
        for _ in range(4):
            assert [(r["name"], r["score"]) for r in rows(server, read)] == scored
        above = "MATCH (p:People) WHERE p.score > 0.2 RETURN p.name AS name, p.part AS part"
        ((name, part),) = [tuple(r.values()) for r in rows(server, above)]
        assert name == "ann" and type(part) is int
        assert rows(server, "MATCH (s:Scratch) RETURN s.score AS s, s.part AS p") == [
            {"s": pytest.approx(0.15), "p": None}
        ]
        text = _script(server)
        assert "SET n.score" in text and "SET n.part" in text
        assert _call(server, "DELETE", "/data/cypher/session") == (200, {"cleared": True})
        assert [r["score"] for r in rows(server, read)] == [None, None]
        for statement in split_cypher_statements(text):
            rows(server, statement)
        assert [(r["name"], r["score"]) for r in rows(server, read)] == scored
        # A column of the table is never written.
        status, refused = _cypher(
            server,
            "CALL gds.graph.project.cypher('people', 'MATCH (n:People) RETURN id(n) AS id', "
            "'MATCH (a:People)-[:IS_BOSS]->(b:People) RETURN id(a) AS source, id(b) AS target')",
        )
        assert status == 200, refused
        status, refused = _cypher(
            server, "CALL gds.pageRank.write('people', {writeProperty: 'name'})"
        )
        assert status == 400 and "`name`" in json.dumps(refused), refused
    finally:
        assert _call(server, "DELETE", "/data/cypher/session") == (200, {"cleared": True})


@pytest.mark.parametrize("rows", [_rows, _bolt_rows], ids=["http", "bolt"])
def test_every_algorithm_writes_as_page_rank_does(server, rows):
    """REQ-2448: gds.degree.write, as each algorithm that answers a value for each node, sets it on
    model nodes and the session's own: read back, in the script, and refused on a model column."""
    read = "MATCH (p:People) RETURN p.name AS name, p.out AS out ORDER BY name"
    try:
        rows(server, "CREATE (:Scratch {n: 7})")
        rows(
            server,
            "CALL gds.graph.project.cypher('ranked', "
            "'MATCH (n:People) RETURN id(n) AS id UNION MATCH (n:Scratch) RETURN id(n) AS id', "
            "'MATCH (a:People)-[:IS_BOSS]->(b:People) RETURN id(a) AS source, id(b) AS target')",
        )
        (row,) = rows(server, "CALL gds.degree.write('ranked', {writeProperty: 'out'})")
        assert set(row) == {
            "nodePropertiesWritten",
            "preProcessingMillis",
            "computeMillis",
            "postProcessingMillis",
            "writeMillis",
            "centralityDistribution",
            "configuration",
        }
        assert row["nodePropertiesWritten"] == 3
        assert row["configuration"]["writeProperty"] == "out"
        # bo's boss is ann: one relationship out of bo.
        assert [(r["name"], r["out"]) for r in rows(server, read)] == [("ann", 0.0), ("bo", 1.0)]
        assert rows(server, "MATCH (s:Scratch) RETURN s.out AS out") == [{"out": 0.0}]
        assert "SET n.out" in _script(server)
        status, refused = _cypher(
            server, "CALL gds.degree.write('ranked', {writeProperty: 'name'})"
        )
        assert status == 400 and "`name`" in json.dumps(refused), refused
    finally:
        assert _call(server, "DELETE", "/data/cypher/session") == (200, {"cleared": True})


@pytest.mark.parametrize("surface", ["http", "bolt"])
def test_a_governed_write_finds_its_node_by_id(server, surface):
    """REQ-394: the WHERE of a SET and a DELETE takes id(n) as a read's does, under the role's own
    row rule and write grant (REQ-041, REQ-2074)."""
    engine = sa.create_engine(server.url, isolation_level="AUTOCOMMIT")

    def held(table: str) -> set:
        with engine.connect() as conn:
            return {tuple(r) for r in conn.execute(sa.text(f"SELECT * FROM public.{table}"))}

    def write(statement: str, **params) -> None:
        if surface == "bolt":
            _bolt_rows(server, statement, **params)
            return
        body = {"query": statement, "variables": params}
        status, answer = _call(server, "POST", "/data/cypher", body)
        assert status == 200, answer

    def id_of(label: str, name: str) -> int:
        body = {"query": f"MATCH (n:{label}) WHERE n.name = '{name}' RETURN id(n) AS id"}
        status, answer = _call(server, "POST", "/data/cypher", body, role=_READER)
        assert status == 200, answer
        return answer["rows"][0]["id"]

    try:
        with engine.connect() as conn:
            conn.execute(
                sa.text(
                    "INSERT INTO public.tasks VALUES "
                    "(1, 'one', 0), (2, 'two', 0), (3, 'three', 0), (4, 'hidden', 0)"
                )
            )
            conn.execute(
                sa.text(
                    "INSERT INTO public.shifts VALUES ('x|y', 1, 'a'), ('x|y', 2, 'b'), ('z', 1, 'c')"
                )
            )
        one, two = id_of("Tasks", "one"), id_of("Tasks", "two")
        hidden = id_of("Tasks", "hidden")
        write("MATCH (n:Tasks) WHERE id(n) = $id SET n.n = $n", id=two, n=5)
        assert held("tasks") == {(1, "one", 0), (2, "two", 5), (3, "three", 0), (4, "hidden", 0)}
        # A row the role may not see is not written, by its number or among others'.
        write(f"MATCH (n:Tasks) WHERE id(n) = {hidden} DELETE n")
        write(f"MATCH (n:Tasks) WHERE id(n) + 0 IN [{hidden}, {two}] SET n.n = 6")
        assert held("tasks") == {(1, "one", 0), (2, "two", 6), (3, "three", 0), (4, "hidden", 0)}
        write("MATCH (n:Tasks) WHERE id(n) = 999999999 DELETE n")
        write("MATCH (n:Tasks) WHERE elementId(n) IN $ids DELETE n", ids=[str(one)])
        assert held("tasks") == {(2, "two", 6), (3, "three", 0), (4, "hidden", 0)}
        write("MATCH (n:Tasks) WHERE id(n) > 0 AND id(n) <> $id DELETE n", id=two)
        assert held("tasks") == {(2, "two", 6), (4, "hidden", 0)}
        write("MATCH (n:Shifts) WHERE id(n) = $id DELETE n", id=id_of("Shifts", "b"))
        assert held("shifts") == {("x|y", 1, "a"), ("z", 1, "c")}
        for test in (f"id(n) = {two}", f"id(n) + 0 = {two}"):
            body = {"query": f"MATCH (n:Tasks) WHERE {test} DELETE n"}
            status, refused = _call(server, "POST", "/data/cypher", body, role=_READER)
            assert status == 403, refused
        assert held("tasks") == {(2, "two", 6), (4, "hidden", 0)}
    finally:
        with engine.connect() as conn:
            conn.execute(sa.text("TRUNCATE public.tasks, public.shifts"))
        engine.dispose()


def test_a_node_an_independent_call_block_returns_has_the_id_it_gives(server):
    """REQ-394: over CALL { } blocks run on their own, as over one statement."""
    (row,) = _rows(
        server,
        "CALL { MATCH (n:People) WHERE n.name = 'bo' RETURN n, id(n) AS i } "
        "CALL { MATCH (c:Codes) WHERE c.name = 'first' RETURN id(c) AS c } RETURN n, i, c",
    )
    (alone,) = _rows(server, "MATCH (n:People) WHERE n.name = 'bo' RETURN n, id(n) AS i")
    assert row["n"]["id"] == row["i"] == alone["i"] == alone["n"]["id"]
    assert (
        row["c"]
        == _rows(server, "MATCH (c:Codes) WHERE c.name = 'first' RETURN id(c) AS i")[0]["i"]
    )


def _node_ids(boot, statement: str) -> dict[str, int]:
    """Each node ``statement`` returns as ``n``, by its name: the number a canvas holds it by."""
    return {r["n"]["properties"]["name"]: r["n"]["id"] for r in _rows(boot, statement)}


def _http_imputed(boot, shown: list[dict]) -> list[dict]:
    """What the Cypher page's auto-impute answers for the nodes ``shown`` (REQ-345)."""
    status, answer = _call(boot, "POST", "/data/impute-relationships", {"nodes": shown})
    assert status == 200, answer
    assert answer["unread"] == []
    return [r["node"] for r in answer["rows"] if "startNode" in r["node"]]


def _bolt_imputed(boot, shown: list[dict]) -> list[dict]:
    """What Neo4j Browser's own probe answers for them."""
    from neo4j import GraphDatabase

    probe = "MATCH (a)-[r]->(b) WHERE id(a) IN $existingNodeIds AND id(b) IN $newNodeIds RETURN r"
    ids = [n["id"] for n in shown]
    with GraphDatabase.driver(f"bolt://127.0.0.1:{boot.ports['bolt']}", auth=(_ROLE, "")) as driver:
        with driver.session() as session:
            found = list(session.run(probe, existingNodeIds=[], newNodeIds=ids))
    return [
        {
            "type": r["r"].type,
            "start": r["r"].start_node.id,
            "end": r["r"].end_node.id,
            "properties": dict(r["r"].items()),
        }
        for r in found
    ]


def _edges(found: list[dict]) -> list[tuple]:
    return sorted((e["type"], e["start"], e["end"], e["properties"].get("since")) for e in found)


@pytest.mark.parametrize("imputed", [_http_imputed, _bolt_imputed], ids=["http", "bolt"])
def test_the_sessions_relationships_are_imputed_among_the_nodes_shown(server, imputed):
    """REQ-345, REQ-2176: between two of the session's nodes, one of them and a model row, and two
    model rows, each once and with its properties, beside the model's own."""
    people = _node_ids(server, "MATCH (n:People) RETURN n")
    ann, bo = people["ann"], people["bo"]
    model = [{"label": "Sales:People", "id": i} for i in (ann, bo)]
    of_model = _edges(imputed(server, model))
    assert [e[1:3] for e in of_model] == [(bo, ann)]
    try:
        for statement in (
            "CREATE (:Chum {name: 'x'})-[:KNOWS {since: 1}]->(:Chum {name: 'y'})",
            "CREATE ({name: 'u'})-[:KNOWS {since: 5}]->({name: 'v'})",
            "MATCH (x:Chum {name: 'x'}), (p:People {id: 1}) CREATE (x)-[:KNOWS {since: 2}]->(p)",
            # Two rows are found together along a relationship of the model (REQ-603).
            "MATCH (b:People {id: 2})-[:IS_BOSS]->(a:People {id: 1}) "
            "CREATE (a)-[:KNOWS {since: 3}]->(b)",
            # A type the model holds too.
            "MATCH (x:Chum {name: 'x'}), (p:People {id: 2}) CREATE (x)-[:IS_BOSS {since: 4}]->(p)",
        ):
            status, made = _cypher(server, statement)
            assert status == 200, made
        own = _node_ids(server, "MATCH (n:Chum) RETURN n")
        x, y = own["x"], own["y"]
        shown = [{"label": "Chum", "id": i} for i in (x, y)]
        assert _edges(imputed(server, shown)) == [("KNOWS", x, y, 1)]
        assert _edges(imputed(server, model)) == sorted([*of_model, ("KNOWS", ann, bo, 3)])
        assert _edges(imputed(server, shown + model)) == sorted(
            [
                *of_model,
                ("KNOWS", x, y, 1),
                ("KNOWS", x, ann, 2),
                ("KNOWS", ann, bo, 3),
                ("IS_BOSS", x, bo, 4),
            ]
        )
        # One end shown alone draws nothing.
        assert imputed(server, shown[:1]) == []
        # Nodes of no label.
        bare = _node_ids(server, "MATCH (n) WHERE n.name IN ['u', 'v'] RETURN n")
        u, v = bare["u"], bare["v"]
        found = imputed(server, [{"label": "", "id": i} for i in (u, v)])
        assert _edges(found) == [("KNOWS", u, v, 5)]
    finally:
        assert _call(server, "DELETE", "/data/cypher/session")[0] == 200
    assert _edges(imputed(server, model)) == of_model


def test_an_imputed_relationship_ends_at_the_nodes_as_they_are_shown(server):
    """The canvas holds a node by the label it was read by and its id: a relationship naming its
    end by another of the node's labels would be drawn to a second copy of it."""
    try:
        for statement in (
            "CREATE (:Alpha:Beta {name: 'x'})",
            "MATCH (p:People {id: 1}) SET p:Star",
            "MATCH (x:Alpha), (p:People {id: 1}) CREATE (x)-[:KNOWS]->(p)",
        ):
            status, made = _cypher(server, statement)
            assert status == 200, made
        for own in ("Alpha", "Beta"):
            for row in ("Star", "People"):
                shown = [
                    {"label": r["n"]["label"], "id": r["n"]["id"]}
                    for label in (own, row)
                    for r in _rows(server, f"MATCH (n:{label}) RETURN n")
                ]
                (edge,) = [e for e in _http_imputed(server, shown) if e["type"] == "KNOWS"]
                ends = {(edge[e]["label"], edge[e]["id"]) for e in ("startNode", "endNode")}
                assert ends <= {(n["label"], n["id"]) for n in shown}, (own, row)
                assert (edge["start"], edge["end"]) == (
                    edge["startNode"]["id"],
                    edge["endNode"]["id"],
                )
    finally:
        assert _call(server, "DELETE", "/data/cypher/session")[0] == 200


@pytest.mark.parametrize("rows", [_rows, _bolt_rows], ids=["http", "bolt"])
def test_a_native_projection_takes_the_sessions_own_labels_and_types(server, rows):
    """REQ-2448, REQ-2174: gds.graph.project takes the labels and relationship types the session
    made beside the model's, as gds.graph.project.cypher does, and an algorithm of each family runs
    on it: bo IS_BOSS ann; ann and bo each ROAD to stop a, and a ROAD to stop b."""
    try:
        rows(
            server,
            "MATCH (ann:People {name: 'ann'}) "
            "CREATE (ann)-[:ROAD]->(:Stop {name: 'a'})-[:ROAD]->(:Stop {name: 'b'})",
        )
        rows(
            server, "MATCH (bo:People {name: 'bo'}), (a:Stop {name: 'a'}) CREATE (bo)-[:ROAD]->(a)"
        )
        (made,) = rows(
            server,
            "CALL gds.graph.project('mix', ['Sales:People', 'Stop'], ['IS_BOSS', 'ROAD']) "
            "YIELD nodeCount, relationshipCount",
        )
        assert made == {"nodeCount": 4, "relationshipCount": 4}
        (own,) = rows(
            server,
            "CALL gds.graph.project('own', {Halt: {label: 'Stop'}}, {WAY: {type: 'ROAD'}}) "
            "YIELD nodeCount, relationshipCount",
        )
        assert own == {"nodeCount": 2, "relationshipCount": 1}
        ranked = {
            r["name"]: r["score"]
            for r in rows(
                server,
                "CALL gds.pageRank.stream('mix') YIELD nodeId, score "
                "RETURN gds.util.asNode(nodeId).name AS name, score",
            )
        }
        assert set(ranked) == {"ann", "bo", "a", "b"}
        assert max(ranked, key=ranked.__getitem__) == "b"
        parts = rows(
            server,
            "CALL gds.wcc.stream('mix') YIELD componentId "
            "RETURN count(DISTINCT componentId) AS parts",
        )
        assert parts == [{"parts": 1}]
        alike = {
            (r["a"], r["b"]): r["similarity"]
            for r in rows(
                server,
                "CALL gds.nodeSimilarity.stream('mix') YIELD node1, node2, similarity "
                "RETURN gds.util.asNode(node1).name AS a, gds.util.asNode(node2).name AS b, "
                "similarity",
            )
        }
        assert alike == {("ann", "bo"): 0.5, ("bo", "ann"): 0.5}
        walked = rows(
            server,
            "MATCH (s:People {name: 'bo'}), (t:Stop {name: 'b'}) "
            "CALL gds.shortestPath.dijkstra.stream('mix', {sourceNode: s, targetNodes: t}) "
            "YIELD nodeIds, totalCost "
            "RETURN [i IN nodeIds | gds.util.asNode(i).name] AS names, totalCost",
        )
        assert walked == [{"names": ["bo", "a", "b"], "totalCost": 2.0}]
    finally:
        assert _call(server, "DELETE", "/data/cypher/session") == (200, {"cleared": True})
