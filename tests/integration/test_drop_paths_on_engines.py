# Copyright (c) 2026 Kenneth Stott
# Canary: 5e0b7c29-d146-48a3-9f72-a1c63d8e04b7
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""What a drop on a graph frame writes (REQ-2135), run by a real server over real rows in the test
stack's Postgres on each engine: a node dropped on a node asks allShortestPaths with a hop limit and
a row cap, a class pill's schema path on Cypher, and a SPARQL frame's OPTIONAL path. Parsing is not
enough: each answers the rows it must, and the rows a path did not reach stay. No path goes through
a parameterized table, and a join declared from both ends answers once."""

# Requirements: REQ-2135, REQ-348

from __future__ import annotations

import json
import os

import httpx
import pytest
import pytest_asyncio

from tests import source_login

pytestmark = [
    pytest.mark.requires_trino,
    pytest.mark.integration,
    pytest.mark.asyncio(loop_scope="session"),
]

_ORG = "drop_paths_e2e"
_CONFIG = "tests/fixtures/node_paths_config.yaml"
_SCHEMA = "node_paths_e2e"


async def _pg():
    import asyncpg

    return await asyncpg.connect(
        host=os.environ.get("PG_HOST", "localhost"),
        port=int(os.environ.get("PG_PORT", "5432")),
        user=os.environ.get("PG_USER", "provisa"),
        password=os.environ.get("PG_PASSWORD", "provisa"),
        database=os.environ.get("PG_DATABASE", "provisa"),
        timeout=15,
    )


async def _seed() -> None:
    conn = await _pg()
    try:
        await conn.execute(f"DROP SCHEMA IF EXISTS {_SCHEMA} CASCADE")
        await conn.execute(f"CREATE SCHEMA {_SCHEMA}")
        # REQ-2387: its source signs in as the source login, which this schema is opened to.
        for statement in source_login.grant_statements(_SCHEMA):
            await conn.execute(statement)
        await conn.execute(f"CREATE TABLE {_SCHEMA}.pets (id int PRIMARY KEY, name text)")
        await conn.execute(f"CREATE TABLE {_SCHEMA}.users (id int PRIMARY KEY, name text)")
        await conn.execute(
            f"CREATE TABLE {_SCHEMA}.inquiries (id int PRIMARY KEY, pet_id int, user_id int)"
        )
        await conn.execute(
            f"CREATE TABLE {_SCHEMA}.assignments_by_breed "
            "(id int PRIMARY KEY, pet_id int, user_id int, staff_id int, _nf_breed_name text)"
        )
        await conn.execute(
            f"CREATE TABLE {_SCHEMA}.staff (id int PRIMARY KEY, name text, boss_id int)"
        )
        await conn.execute(f"INSERT INTO {_SCHEMA}.pets VALUES (1, 'Rex'), (2, 'Tom'), (3, 'Ivy')")
        await conn.execute(f"INSERT INTO {_SCHEMA}.users VALUES (1, 'Ann'), (2, 'Bo')")
        await conn.execute(
            f"INSERT INTO {_SCHEMA}.inquiries VALUES (10, 1, 1), (11, 2, 1), (12, NULL, 2)"
        )
        # Would join Bo to Ivy, whom no inquiry reaches, and Cy to Dee, if a path read it.
        await conn.execute(
            f"INSERT INTO {_SCHEMA}.assignments_by_breed VALUES (20, 3, 2, 3, 'beagle'), "
            "(21, 3, 2, 4, 'beagle')"
        )
        await conn.execute(
            f"INSERT INTO {_SCHEMA}.staff VALUES (1, 'Ana', NULL), (2, 'Ben', 1), (3, 'Cy', 2), "
            "(4, 'Dee', NULL)"
        )
    finally:
        await conn.close()


async def _drop() -> None:
    conn = await _pg()
    try:
        await conn.execute(f"DROP SCHEMA IF EXISTS {_SCHEMA} CASCADE")
    finally:
        await conn.close()


@pytest_asyncio.fixture(scope="module", params=["duckdb", "pg", "trino"])
async def server(request):
    from tests.integration.isolated_server import IsolatedServer, drop_org_schema

    await _seed()
    org = f"{_ORG}_{request.param}"
    instance = IsolatedServer(
        org,
        engine=request.param,
        config=_CONFIG,
        env={"PROVISA_PUBLIC_URL": "https://paths.example"},  # a subject's IRI starts with it
    )
    instance.start()
    try:
        yield instance
    finally:
        instance.stop_process()
        await _drop()
        await drop_org_schema(org)


async def _cypher(server, query: str) -> dict:
    async with httpx.AsyncClient(base_url=server.base_url, timeout=120.0) as client:
        resp = await client.post(
            "/data/cypher",
            json={"query": query, "variables": {}},
            headers={"X-Provisa-Role": "org_admin"},
        )
    assert resp.status_code == 200, resp.text
    return resp.json()


async def _node_labels(server) -> list[dict]:
    async with httpx.AsyncClient(base_url=server.base_url, timeout=120.0) as client:
        resp = await client.get("/data/graph-schema", headers={"X-Provisa-Role": "org_admin"})
    assert resp.status_code == 200, resp.text
    return resp.json()["node_labels"]


def _written(n: dict) -> str:
    """A label as the UI writes it: the sidebar's compound label."""
    return f"{n['domain_label']}:{n['table_label']}" if n["domain_label"] else n["table_label"]


async def _labels(server) -> dict[str, str]:
    """Each model table's label. A system domain's label is no table of this model: the ontology
    Class a table is grounded in shares its table label where the Class is named for the table
    (staff's Class "Staff" is Ontology:Staff, REQ-2163), and is read by its qualified label
    (_class_label)."""
    return {
        n["table_label"].lower(): _written(n)
        for n in await _node_labels(server)
        if not n["system_domain"]
    }


async def _class_label(server, table_label: str) -> str:
    """The ontology Class named for a table (REQ-2163): a label no relationship reaches."""
    (label,) = [
        _written(n)
        for n in await _node_labels(server)
        if n["system_domain"] and n["table_label"] == table_label
    ]
    return label


def _path_nodes(row: dict) -> list[dict]:
    path = row["p"]
    return (json.loads(path) if isinstance(path, str) else path)["nodes"]


async def test_a_node_on_a_node_finds_the_path_through_the_class_between(server):
    labels = await _labels(server)
    body = await _cypher(
        server,
        f"MATCH p = allShortestPaths((a:{labels['users']})-[*..4]-(b:{labels['pets']}))\n"
        "WHERE a.id = 1 AND b.id = 2\nRETURN p\nLIMIT 25",
    )
    assert len(body["rows"]) == 1, body
    nodes = _path_nodes(body["rows"][0])
    assert [n["properties"]["id"] for n in nodes] == [1, 11, 2]
    # The frame finds each end's key by the label its nodes come back with.
    assert nodes[0]["label"] == labels["users"]


async def test_two_nodes_nothing_joins_have_no_path(server):
    labels = await _labels(server)
    body = await _cypher(
        server,
        f"MATCH p = shortestPath((a:{labels['users']})-[*..4]-(b:{labels['pets']}))\n"
        "WHERE a.id = 2 AND b.id = 3\nRETURN p\nLIMIT 25",
    )
    assert body["rows"] == []


async def test_a_class_pill_is_read_through_its_schema_path(server):
    labels = await _labels(server)
    body = await _cypher(
        server,
        f"MATCH (a:{labels['users']})\n"
        f"OPTIONAL MATCH (a)-[r1:SUBMITTED_BY]-(i:{labels['inquiries']})-[r2:ABOUT]-(b:{labels['pets']})\n"
        "RETURN a.name AS u, b.name AS pet ORDER BY u, pet",
    )
    assert [(r["u"], r["pet"]) for r in body["rows"]] == [
        ("Ann", "Rex"),
        ("Ann", "Tom"),
        ("Bo", None),
    ]


async def test_a_sparql_drop_keeps_the_rows_its_path_does_not_reach(server):
    async with httpx.AsyncClient(base_url=server.base_url, timeout=120.0) as client:
        vocab = await client.get("/data/sparql/vocabulary", headers={"X-Provisa-Role": "org_admin"})
        assert vocab.status_code == 200, vocab.text
        classes = {c["iri"].rsplit("/", 1)[1]: c["iri"] for c in vocab.json()["classes"]}
        rel = vocab.json()["prefixes"]["rel"]
        resp = await client.post(
            "/data/sparql",
            content=(
                f"SELECT * WHERE {{ ?u a <{classes['users']}> . "
                f"OPTIONAL {{ ?i <{rel}SUBMITTED_BY> ?u . ?i a <{classes['inquiries']}> . "
                f"?i <{rel}ABOUT> ?p . ?p a <{classes['pets']}> . }} }} LIMIT 250"
            ),
            headers={
                "Content-Type": "application/sparql-query",
                "Accept": "application/sparql-results+json",
                "X-Provisa-Role": "org_admin",
            },
        )
    assert resp.status_code == 200, resp.text
    bindings = resp.json()["results"]["bindings"]
    reached = sorted(b["p"]["value"].rsplit("/", 1)[1] for b in bindings if "p" in b)
    assert reached == ["1", "2"]
    assert len({b["u"]["value"] for b in bindings}) == 2


def _on_the_engine(server) -> str:
    """The hint that has the engine run the statement, a read of one source going to that source
    otherwise. The PostgreSQL engine runs in a container, whose localhost is not the source's: its
    statement goes to the source, PostgreSQL too."""
    return "" if server.engine == "pg" else "// @provisa route=federated\n"


async def _refused(server, query: str, code: str) -> None:
    """REQ-778: what the engine cannot answer because of what it is, said by name."""
    async with httpx.AsyncClient(base_url=server.base_url, timeout=120.0) as client:
        resp = await client.post(
            "/data/cypher",
            json={"query": query, "variables": {}},
            headers={"X-Provisa-Role": "org_admin"},
        )
    assert resp.status_code == 400, resp.text
    assert resp.json()["code"] == code, resp.text


@pytest.mark.parametrize("hops", [3, 4, 5, 6, 8, 10])
@pytest.mark.parametrize("func", ["shortestPath", "allShortestPaths"])
@pytest.mark.parametrize("ends", ["both", "start"])
async def test_a_longer_hop_limit_is_answered_on_every_engine(server, func, hops, ends):
    """REQ-348: the search has a step a hop, each read by the later ones. An engine that computes a
    step again wherever it is read answers a longer limit too."""
    staff = (await _labels(server))["staff"]
    far = " AND b.id = 1" if ends == "both" else ""
    query = (
        f"{_on_the_engine(server)}MATCH p = {func}((a:{staff})-[:BOSS*..{hops}]->(b:{staff}))\n"
        f"WHERE a.id = 3{far}\nRETURN b.name AS boss, length(p) AS hops ORDER BY hops"
    )
    if server.engine == "trino" and hops == 10:
        # More stages than Trino runs in one query.
        await _refused(server, query, "cypher.too_many_stages")
        return
    body = await _cypher(server, query)
    reached = [("Ana", 2)] if ends == "both" else [("Ben", 1), ("Ana", 2)]
    assert [(r["boss"], r["hops"]) for r in body["rows"]] == reached


@pytest.mark.parametrize("func", ["shortestPath", "allShortestPaths"])
@pytest.mark.parametrize("hops", ["..3", "..10", ""])
async def test_every_pair_of_ends_has_its_shortest_path(server, func, hops):
    """REQ-348, issue 448: neither end narrowed, each pair is answered, not one of the statement."""
    staff = (await _labels(server))["staff"]
    query = (
        f"{_on_the_engine(server)}MATCH p = {func}((a:{staff})-[:BOSS*{hops}]->(b:{staff}))\n"
        "RETURN a.name AS who, b.name AS boss, length(p) AS hops ORDER BY who, hops"
    )
    if server.engine == "trino" and not hops:
        # Trino writes the walk out to the maximum depth, a thousand hops, when it plans it.
        await _refused(server, query, "cypher.nested_too_deep")
        return
    if server.engine == "trino" and hops == "..10":
        # More stages than Trino runs in one query.
        await _refused(server, query, "cypher.too_many_stages")
        return
    body = await _cypher(server, query)
    assert [(r["who"], r["boss"], r["hops"]) for r in body["rows"]] == [
        ("Ben", "Ana", 1),
        ("Cy", "Ben", 1),
        ("Cy", "Ana", 2),
    ]


@pytest.mark.parametrize(
    "pattern",
    ["shortestPath((a:{s})-[:BOSS*..4]->(b:{s}))", "(a:{s})-[:BOSS*..3]->(b:{s})"],
    ids=["shortest", "any"],
)
async def test_a_recursive_walks_path_is_its_nodes_in_order_on_every_engine(server, pattern):
    """REQ-348: the path's own nodes, a list each step of the walk adds to, from the engine."""
    staff = (await _labels(server))["staff"]
    body = await _cypher(
        server,
        f"{_on_the_engine(server)}MATCH p = {pattern.format(s=staff)}\n"
        "WHERE b.id = 1 RETURN a.name AS who, p, nodes(p) AS stops ORDER BY who",
    )
    named = [(r["who"], [n["properties"]["name"] for n in _path_nodes(r)]) for r in body["rows"]]
    assert [[n["properties"]["name"] for n in r["stops"]] for r in body["rows"]] == [
        nodes for _, nodes in named
    ]
    assert named == [
        ("Ben", ["Ben", "Ana"]),
        ("Cy", ["Cy", "Ben", "Ana"]),
    ]


@pytest.mark.parametrize("func", ["shortestPath", "allShortestPaths"])
async def test_a_path_function_goes_round_a_parameterized_table(server, func):
    labels = await _labels(server)
    body = await _cypher(
        server,
        f"MATCH p = {func}((a:{labels['users']})-[*..4]-(b:{labels['pets']}))\n"
        "WHERE a.id = 2 AND b.id = 3\nRETURN p\nLIMIT 25",
    )
    assert body["rows"] == []


async def test_an_any_path_goes_round_a_parameterized_table(server):
    labels = await _labels(server)
    body = await _cypher(
        server,
        f"MATCH (a:{labels['users']})-[*1..4]-(b:{labels['pets']})\n"
        "RETURN a.name AS u, b.name AS pet ORDER BY u, pet",
    )
    assert ("Bo", "Ivy") not in [(r["u"], r["pet"]) for r in body["rows"]]
    assert ("Ann", "Rex") in [(r["u"], r["pet"]) for r in body["rows"]]


@pytest.mark.parametrize(
    "pattern",
    [
        "allShortestPaths((a:{staff})-[*..4]->(b:{staff}))",
        "(a:{staff})-[*1..4]->(b:{staff})",
        "(a:{staff})-[:BOSS|ON_ROSTER|ROSTERED*1..4]->(b:{staff})",
    ],
    ids=["all-shortest", "any-path", "named-types"],
)
async def test_a_recursive_walk_goes_round_a_parameterized_table(server, pattern):
    labels = await _labels(server)
    body = await _cypher(
        server,
        f"MATCH p = {pattern.format(staff=labels['staff'])}\nWHERE a.id = 3\nRETURN b.name AS s",
    )
    assert {r["s"] for r in body["rows"]} == {"Ana", "Ben"}


async def test_a_walk_with_no_hop_reaches_each_start_alone(server):
    """A range including zero hops: each start node is its own path, then the walk goes on."""
    labels = await _labels(server)
    body = await _cypher(
        server,
        f"MATCH p = (a:{labels['staff']})-[*0..4]->(b:{labels['staff']})\n"
        "WHERE a.id = 3\nRETURN b.name AS s",
    )
    assert sorted(r["s"] for r in body["rows"]) == ["Ana", "Ben", "Cy"]


async def test_a_walk_over_a_class_no_relationship_reaches_is_answered(server):
    """REQ-603 (amended 2026-12-07): a walk between nodes of an ontology Class, which no
    relationship reaches, is answered as Cypher answers it, never refused V002: no path of a hop
    or more, and each node its own path of none."""
    staff = await _class_label(server, "Staff")
    every = await _cypher(server, f"MATCH (a:{staff}) RETURN count(*) AS n")
    (row,) = every["rows"]
    assert row["n"] == 4
    for walk in (
        f"MATCH p = allShortestPaths((a:{staff})-[*..4]->(b:{staff})) RETURN count(*) AS n",
        f"MATCH p = (a:{staff})-[*1..4]->(b:{staff}) RETURN count(*) AS n",
        f"MATCH (a:{staff})-[:BOSS*1..4]->(b:{staff}) RETURN count(*) AS n",
    ):
        assert (await _cypher(server, walk))["rows"] == [{"n": 0}], walk
    alone = await _cypher(server, f"MATCH (a:{staff})-[*0..4]->(b:{staff}) RETURN count(*) AS n")
    assert alone["rows"] == [{"n": 4}]
    optional = await _cypher(
        server,
        f"MATCH (a:{staff}) OPTIONAL MATCH (a)-[*1..4]->(b:{staff}) "
        "RETURN count(*) AS n, count(b) AS reached",
    )
    assert optional["rows"] == [{"n": 4, "reached": 0}]


async def test_a_path_named_to_end_on_a_parameterized_table_is_refused_by_name(server):
    labels = await _labels(server)
    async with httpx.AsyncClient(base_url=server.base_url, timeout=120.0) as client:
        resp = await client.post(
            "/data/cypher",
            json={
                "query": (
                    f"MATCH p = shortestPath((a:{labels['users']})"
                    f"-[*..4]-(b:{labels['assignmentsbybreed']})) RETURN p"
                ),
                "variables": {},
            },
            headers={"X-Provisa-Role": "org_admin"},
        )
    assert resp.status_code == 400, resp.text
    assert "a path cannot include" in resp.text


async def test_a_join_declared_from_both_ends_answers_once(server):
    labels = await _labels(server)
    body = await _cypher(
        server,
        f"MATCH p = allShortestPaths((a:{labels['users']})-[*..4]-(b:{labels['inquiries']}))\n"
        "WHERE a.id = 2 AND b.id = 12\nRETURN p\nLIMIT 25",
    )
    assert len(body["rows"]) == 1, body


async def test_the_vocabulary_and_the_schema_say_what_a_drop_needs(server):
    async with httpx.AsyncClient(base_url=server.base_url, timeout=120.0) as client:
        headers = {"X-Provisa-Role": "org_admin"}
        vocab = (await client.get("/data/sparql/vocabulary", headers=headers)).json()
        schema = (await client.get("/data/graph-schema", headers=headers)).json()
    classes = {c["iri"].rsplit("/", 1)[1]: c for c in vocab["classes"]}
    assert classes["assignments_by_breed"]["parameterized"] is True
    assert classes["users"]["parameterized"] is False
    joins = {e["type"]: e["join"] for e in vocab["edges"]}
    assert joins["SUBMITTED"] == joins["SUBMITTED_BY"]
    assert joins["SUBMITTED"] != joins["ABOUT"]
    rels = {r["type"]: r["join"] for r in schema["relationship_types"]}
    assert rels["SUBMITTED"] == rels["SUBMITTED_BY"]


@pytest.mark.parametrize(
    "query",
    [
        "MATCH ()-[r:ASSIGNED_TO]->() RETURN r LIMIT 25",
        "MATCH ()-[r:ROSTERED]-() RETURN r LIMIT 25",
        "MATCH (a)-[r:ASSIGNED_TO]->(u:{users}) RETURN u.name AS u",
    ],
    ids=["type-chip", "undirected", "free-left"],
)
async def test_a_free_node_never_reads_a_parameterized_table(server, query):
    # REQ-2135: the relationship-type chip on a type only assignments_by_breed carries is no read
    # of it (no argument was asked for): it answers no rows, never the table's parameter refusal.
    labels = await _labels(server)
    body = await _cypher(server, query.format(users=labels["users"]))
    assert body["rows"] == []
