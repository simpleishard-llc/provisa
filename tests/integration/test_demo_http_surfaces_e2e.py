# Copyright (c) 2026 Kenneth Stott
# Canary: 43a272c9-63df-4898-8735-1398c5ff50dc
# Canary: placeholder
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""E2E: the default demo's HTTP surfaces, asked as a client asks them.

The ``test`` instance: the smoke check's isolated instance of the default demo (native DuckDB
engine, its own embedded PostgreSQL control plane, the pet store, the shelter's GraphQL API and the
gRPC demo on leased ports). These cases ran in the browser lane, which never opened a page for them
(test-overlap audit, maintainer 2026-11-20): Cypher reads across the demo's sources and what a
node, an edge and a path look like; its Classes, counted and read without their parameterized
tables; Cypher writes and their counts; the schema version; the
unauthenticated endpoints; the REST and SSE reads of a table; the ingest refusals; the model's
relationships; a source's write operations registered as commands; and the export of the demo's
graph into a Neo4j server.
"""

# Requirements: REQ-027, REQ-219, REQ-222, REQ-331, REQ-345, REQ-414, REQ-536, REQ-537, REQ-539,
# Requirements: REQ-594, REQ-598, REQ-603, REQ-670, REQ-713, REQ-717, REQ-719, REQ-720, REQ-750,
# Requirements: REQ-348, REQ-751, REQ-777, REQ-797, REQ-1924, REQ-1986, REQ-2163, REQ-2168, REQ-2448

from __future__ import annotations

import os
import re
import time
from collections import Counter
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import httpx
import pytest

from tests import demo_walk
from tests.smoke import test_main_is_startable as smoke
from tests.smoke.test_main_is_startable import Instance

# isolated: the instance is the smoke check's, which writes the demo's files and owns its ports.
pytestmark = [pytest.mark.integration, pytest.mark.isolated]

_ADMIN = {"X-Provisa-Role": "org_admin"}
_TIMEOUT = 120.0


@pytest.fixture(scope="module")
def instance() -> Iterator[Instance]:
    yield from smoke.instance.__wrapped__()


def _cypher(inst: Instance, query: str, params: dict | None = None) -> httpx.Response:
    body: dict[str, Any] = {"query": query}
    if params is not None:
        body["variables"] = params
    return httpx.post(f"{inst.url}/data/cypher", json=body, headers=_ADMIN, timeout=_TIMEOUT)


def _cypher_ok(inst: Instance, query: str) -> dict:
    resp = _cypher(inst, query)
    assert resp.status_code == 200, resp.text[:2000]
    body = resp.json()
    assert "error" not in body, body
    assert "columns" in body, body
    return body


#: How long the demo's entities may take to be built first, on a machine shared with other lanes.
_FIRST_BUILDS_SECONDS = 180


def _walk_of_entities(inst: Instance, query: str) -> dict:
    """``query``'s answer once the entity views it reads are built: they are built after the
    instance is ready (REQ-2281), and a read is refused by name until they are (REQ-1920)."""
    deadline = time.monotonic() + _FIRST_BUILDS_SECONDS
    while time.monotonic() < deadline:
        resp = _cypher(inst, query)
        if resp.status_code == 200 or "their build has no completion time" not in resp.text:
            break
        time.sleep(1)
    return _cypher_ok(inst, query)


def _admin_gql(inst: Instance, query: str) -> dict:
    resp = httpx.post(
        f"{inst.url}/admin/graphql", json={"query": query}, headers=_ADMIN, timeout=_TIMEOUT
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert "errors" not in body, body["errors"]
    return body["data"]


# --- Cypher reads across the demo's sources -----------------------------------------------------


def test_a_breed_filter_across_the_pet_store_and_the_shelter_resolves_breed_name(instance):
    """A pet reaches the assignments of its breed through animal_breeds (BREED_INFO, then
    ASSIGNMENT_BREED); every pattern hangs off the inquiry, so no pattern is a cross join (V002)."""
    _cypher_ok(
        instance,
        """
        MATCH (a:Inquiries)
        OPTIONAL MATCH (a:Inquiries)-[r1:HAS_PETS]->(b:Pets)
        OPTIONAL MATCH (b:Pets)-[r2:BREED_INFO]->(e:AnimalBreeds)
        OPTIONAL MATCH (c:Assignments)-[r4:ASSIGNMENT_BREED]->(e:AnimalBreeds)
        OPTIONAL MATCH (c:Assignments)-[r3:ASSIGNMENT_EMPLOYEE]->(d:Employees)
        OPTIONAL MATCH (a)-[rUsers:SUBMITTED_BY]-(mUsers:PetStore:Users)
        WHERE NOT b.id IN [2]
        AND NOT c.breedName IN ['Maine Coon']
        RETURN a, b, c, d, e, rUsers, mUsers, r1, r2, r3, r4
        """,
    )


def test_union_all_of_node_and_relationship_emails_runs(instance):
    """REQ-777: UNION ALL of an unlabelled node read and an unlabelled relationship read."""
    _cypher_ok(
        instance,
        """MATCH (n)
WHERE n.email IS NOT NULL
RETURN DISTINCT "node" AS entity, n.email AS email
LIMIT 25
UNION ALL
MATCH ()-[r]-()
WHERE r.email IS NOT NULL
RETURN DISTINCT "relationship" AS entity, r.email AS email
LIMIT 25""",
    )


def test_a_variable_length_cross_source_path_reaches_its_nodes(instance):
    """Inquiries -> Pets -> AnimalBreeds -> Assignments -> Employees, within five hops, and
    Inquiries -> Users -> Party (or its golden record) -> EmployeeDirectory -> Employees.

    REQ-348, REQ-751: a walk taken either way is every path of the data within its bound, no
    relationship twice, not the shortest routes of the model alone: an inquiry also reaches an
    employee by another inquiry about the same pet, or by the user who made another. How many
    paths, by which labels and through how many nodes is counted from the demo's own rows, with no
    part of the engine (tests/demo_walk.py)."""
    walk = "(n:PetStore:Inquiries)-[*..5]-(mEmployees:Shelter:Employees)"
    paths = [
        row["r"]
        for row in _walk_of_entities(instance, f"MATCH r = {walk} RETURN r LIMIT 2500")["rows"]
    ]
    # Fewer than the limit: every path, not the first of them.
    assert len(paths) == demo_walk.INQUIRY_TO_EMPLOYEE_PATHS < 2500
    held = Counter(
        name for name, _ in {(n["tableLabel"], n["id"]) for path in paths for n in path["nodes"]}
    )
    assert held == demo_walk.INQUIRY_TO_EMPLOYEE_NODES
    counted = demo_walk.paths("Inquiries", "Employees", 5)
    assert Counter(tuple(n["tableLabel"] for n in path["nodes"]) for path in paths) == Counter(
        tuple(name for name, _ in nodes) for nodes in counted
    )
    for path in paths:
        nodes, edges = path["nodes"], path["edges"]
        assert (nodes[0]["tableLabel"], nodes[-1]["tableLabel"]) == ("Inquiries", "Employees")
        assert len(edges) == len(nodes) - 1 <= 5, path
        assert len({e["identity"] for e in edges}) == len(edges), path
        for i, edge in enumerate(edges):
            met = {(n["label"], n["id"]) for n in (edge["startNode"], edge["endNode"])}
            assert met == {(n["label"], n["id"]) for n in nodes[i : i + 2]}, path

    def pairs(pattern: str) -> set[tuple]:
        read = f"MATCH {pattern} RETURN DISTINCT n.id AS n, mEmployees.id AS e"
        return {(row["n"], row["e"]) for row in _cypher_ok(instance, read)["rows"]}

    reached = pairs(walk)
    by_pet = pairs(
        "(n:PetStore:Inquiries)-[:HAS_PETS]->(:Pets)-[:BREED_INFO]->()-[:BREED_ASSIGNMENTS]->()"
        "-[:ASSIGNMENT_EMPLOYEE]->(mEmployees:Shelter:Employees)"
    )
    assert by_pet and by_pet <= reached, by_pet - reached
    # Through a party (REQ-2475): Robert, whom the user Bob is suggested for, has no assignment.
    assert {e for _, e in reached} - {e for _, e in by_pet}, reached


def test_a_role_held_to_the_relationships_walks_from_a_user_to_the_pets_it_reads(instance):
    """REQ-603: a walk over nodes of several types is checked hop by hop from a start whose table
    registers its primary key, as the demo's users do. The role reads only the pets on sale."""
    walk = "MATCH (u:PetStore:Users)-[*..2]-(p:PetStore:Pets) RETURN DISTINCT p.id AS id"
    resp = httpx.post(
        f"{instance.url}/data/cypher",
        json={"query": walk},
        headers={"X-Provisa-Role": smoke.RESTRICTED},
        timeout=_TIMEOUT,
    )
    assert resp.status_code == 200, resp.text[:2000]
    on_sale = {pet["id"] for pet in demo_walk.demo_rows()["pets"] if pet["available"]}
    assert {row["id"] for row in resp.json()["rows"]} == on_sale


def test_a_variable_length_path_returning_its_ends_answers_nodes(instance):
    body = _walk_of_entities(
        instance,
        "MATCH r = ((a:PetStore:Inquiries)-[*..5]-(b:Shelter:Employees)) RETURN a, b LIMIT 5",
    )
    assert "a" in body["columns"] and "b" in body["columns"], body["columns"]
    assert body["rows"], body
    first = body["rows"][0]
    for end in ("a", "b"):
        assert first[end]["label"], first
        assert isinstance(first[end]["properties"], dict), first


# --- What a node, an edge and a path look like (REQ-750) -----------------------------------------


def test_a_node_is_answered_with_id_label_table_label_and_properties(instance):
    body = _cypher_ok(instance, "MATCH (n:Pets) RETURN n LIMIT 1")
    assert body["rows"], body
    node = body["rows"][0]["n"]
    assert set(node) == {"id", "label", "tableLabel", "properties"}, node
    assert node["label"].endswith("Pets"), node
    assert isinstance(node["properties"], dict), node


def test_an_edge_is_answered_with_identity_start_end_type_and_properties(instance):
    body = _cypher_ok(instance, "MATCH (n:Inquiries)-[r]->(m) RETURN r LIMIT 1")
    assert body["rows"], body
    edge = body["rows"][0]["r"]
    for key in ("identity", "start", "end", "type", "properties", "startNode", "endNode"):
        assert key in edge, edge
    assert edge["start"] == edge["startNode"]["id"], edge
    assert edge["end"] == edge["endNode"]["id"], edge


def test_a_path_is_answered_with_its_nodes_and_edges(instance):
    body = _cypher_ok(
        instance, "MATCH p = (a:Inquiries)-[:HAS_PETS*1..2]->(b:Pets) RETURN p LIMIT 1"
    )
    assert body["rows"], body
    path = body["rows"][0]["p"]
    assert set(path) == {"nodes", "edges"}, path
    assert len(path["nodes"]) == len(path["edges"]) + 1, path
    assert all(e["type"] == "HAS_PETS" for e in path["edges"]), path


def test_a_path_collapsed_to_one_virtual_edge(instance):
    """REQ-2168: from a pet through its breed and an assignment to the employee, one edge, over
    HTTP and Bolt; it is the pets' and employees' own values, and no write."""
    from neo4j import GraphDatabase

    # The statement docs/commands.md gives.
    path = (
        "MATCH (p:Pets)-[:BREED_INFO]->()-[:BREED_ASSIGNMENTS]->()-[:ASSIGNMENT_EMPLOYEE]->"
        "(e:Employees) "
    )
    query = path + "RETURN DISTINCT p, e, apoc.create.vRelationship(p, 'CARED_FOR_BY', {}, e) AS r"
    wanted = {
        (row["p"], row["e"])
        for row in _cypher_ok(instance, path + "RETURN p.id AS p, e.id AS e")["rows"]
    }
    assert wanted
    rows = _cypher_ok(instance, query)["rows"]
    assert len(rows) == len(wanted)
    for row in rows:
        edge = row["r"]
        assert (edge["type"], edge["virtual"], edge["properties"]) == ("CARED_FOR_BY", True, {})
        assert (edge["start"], edge["end"]) == (row["p"]["id"], row["e"]["id"]), row
    assert {(r["p"]["properties"]["id"], r["e"]["properties"]["id"]) for r in rows} == wanted
    assert len({r["r"]["identity"] for r in rows}) == len(rows)
    with GraphDatabase.driver(
        f"bolt://127.0.0.1:{instance.bolt}", auth=("org_admin", "")
    ) as driver:
        with driver.session() as session:
            records = list(session.run(query))
    assert {(r["p"]["id"], r["e"]["id"]) for r in records} == wanted
    for record in records:
        assert record["r"].type == "CARED_FOR_BY"
        assert record["r"].start_node.element_id == record["p"].element_id
        assert record["r"].end_node.element_id == record["e"].element_id


def test_a_label_dropped_on_a_collapsed_path_keeps_its_virtual_edges(instance):
    """REQ-2135, REQ-2168: the statement the Graph page writes for AnimalBreeds dropped on the
    collapsed path (provisa-ui/src/__tests__/GraphDropShortLabels.test.ts) answers the same virtual
    relationships, each pet joined to its breed beside them."""
    call = "apoc.create.vRelationship(p, 'CARED_FOR_BY', {}, e)"
    path = "MATCH (p:Pets)-[:BREED_INFO]->()-[:BREED_ASSIGNMENTS]->()-[:ASSIGNMENT_EMPLOYEE]->"
    before = _cypher_ok(instance, f"{path}(e:Employees) RETURN p, e, {call}")
    dropped = _cypher_ok(
        instance,
        "MATCH (p:PetStore:Pets)-[:BREED_INFO]->(:Shelter:AnimalBreeds)"
        "-[:BREED_ASSIGNMENTS]->(:Shelter:Assignments)"
        "-[:ASSIGNMENT_EMPLOYEE]->(e:Shelter:Employees)\n"
        "OPTIONAL MATCH (p)-[rAnimalBreeds:BREED_INFO]-(mAnimalBreeds:Shelter:AnimalBreeds)\n"
        f"RETURN p, e, {call}, rAnimalBreeds, mAnimalBreeds",
    )

    def virtual(body: dict) -> set[int]:
        edges = [row[body["columns"][2]] for row in body["rows"]]
        assert all(e["virtual"] and e["type"] == "CARED_FOR_BY" for e in edges), edges
        return {e["identity"] for e in edges}

    assert virtual(before)
    assert virtual(dropped) == virtual(before)
    for row in dropped["rows"]:
        assert row["mAnimalBreeds"]["label"] == "Shelter:AnimalBreeds"
        assert row["rAnimalBreeds"]["start"] == row["p"]["id"]
        assert row["rAnimalBreeds"]["end"] == row["mAnimalBreeds"]["id"]


@pytest.mark.parametrize(
    "cypher",
    [
        # A junction hop: its junction (_term_refs) is a governed relation under rTableColumns__via.
        "MATCH (n:Ontology:Terms) OPTIONAL MATCH "
        "(n)-[rTableColumns:REFERENCED_BY]-(mTableColumns:Meta:TableColumns) "
        "RETURN n, rTableColumns, mTableColumns LIMIT 1000",
        # An FK hop: its far node is a governed relation under mRegisteredTa.
        "MATCH (n:Meta:TableColumns) OPTIONAL MATCH "
        "(n)-[rRegisteredTa:HAS_TABLE_COLUMNS]-(mRegisteredTa:Meta:RegisteredTables) "
        "RETURN n, rRegisteredTa, mRegisteredTa LIMIT 2500",
    ],
    ids=["junction", "fk"],
)
def test_an_explorer_label_click_hop_under_mixed_case_variables_is_answered(instance, cypher):
    """The Cypher explorer's label-click statement (2026-11-28): each relation of the OPTIONAL
    hop, governed under a mixed-case variable, binds the qualifiers that read it."""
    body = _cypher_ok(instance, cypher)
    assert body["rows"], body
    far = body["columns"][2]  # the hop's far node, the third returned
    assert any(row[far] is not None for row in body["rows"]), body["rows"][:3]


def test_a_cypher_answer_says_whether_it_came_from_the_cache(instance):
    """REQ-536: every data response names its cache status; a HIT also names its age."""
    resp = _cypher(instance, "MATCH (n:Meta:RegisteredTables) RETURN n LIMIT 1")
    assert resp.status_code == 200, resp.text
    status = resp.headers.get("x-provisa-cache")
    assert status in ("HIT", "MISS"), dict(resp.headers)
    if status == "HIT":
        assert int(resp.headers["x-provisa-cache-age"]) >= 0, dict(resp.headers)


# --- The demo's Classes, counted and read without their parameterized tables (REQ-1986) -----------


def test_a_class_grounded_in_a_lookup_alone_is_no_label_of_the_graph_page(instance):
    """The Class order is grounded in get_order_by_id alone, which requires an order id: it is not
    offered, and says why, so it is no label the page leaves uncounted."""
    resp = httpx.get(f"{instance.url}/data/graph-counts", headers=_ADMIN, timeout=_TIMEOUT)
    assert resp.status_code == 200, resp.text
    counts = resp.json()["label_counts"]
    assert "Ontology:Order" not in counts
    # REQ-2281: the store's users are its customers (config/provisa-install.yaml).
    assert "Ontology:Customer" in counts
    uncounted = {k: e["error"] for k, e in counts.items() if e["count"] is None}
    assert [k for k, why in uncounted.items() if "requires the parameter" in why] == [], uncounted
    terms = httpx.get(f"{instance.url}/admin/glossary/terms", headers=_ADMIN, timeout=_TIMEOUT)
    assert terms.status_code == 200, terms.text
    (why,) = [t["class_refused"] for t in terms.json() if t["name"] == "order"]
    assert why == (
        "Class 'order' has no table that is read without a parameter: "
        "pet_store.order_by_id requires orderId"
    )


def test_a_class_is_read_without_its_parameterized_table(instance):
    """The store's users are the Class customer (REQ-2281), read from users. The Class user is
    grounded in get_user_by_name alone, which requires a name: it gives the Class no rows, so the
    Class is refused, naming why, and none of its rows is read as a customer."""
    users = len(smoke._sql_rows(instance, "SELECT id FROM pet_store.users"))
    assert users > 0
    read = smoke._sql_rows(instance, 'SELECT _source_table FROM ontology."customer"')
    assert [r["_source_table"] for r in read] == ["pet_store.users"] * users
    counted = _cypher_ok(instance, "MATCH (n:Ontology:Customer) RETURN count(n) AS n")
    assert counted["rows"] == [{"n": users}]
    terms = httpx.get(f"{instance.url}/admin/glossary/terms", headers=_ADMIN, timeout=_TIMEOUT)
    assert terms.status_code == 200, terms.text
    (why,) = [t["class_refused"] for t in terms.json() if t["name"] == "user"]
    assert why == (
        "Class 'user' has no table that is read without a parameter: "
        "pet_store.user_by_name requires username"
    )


# --- Graph algorithms (REQ-2448) ---------------------------------------------------------------------


def test_the_graph_analytics_example_in_the_docs_answers_what_the_page_says(instance):
    """REQ-2448: the statements of docs/cypher.md's Graph Analytics section, sent as written."""
    page = (Path(__file__).resolve().parents[2] / "docs" / "cypher.md").read_text(encoding="utf-8")
    section = page.split("\n## Graph Analytics\n", 1)[1].split("\n---\n", 1)[0]
    statements = re.findall(r"```cypher\n(.*?)```", section, re.DOTALL)
    try:
        project, stream, read_back, write, kept, drop = (
            _cypher_ok(instance, s)["rows"] for s in statements
        )
    finally:
        cleared = httpx.delete(
            f"{instance.url}/data/cypher/session", headers=_ADMIN, timeout=_TIMEOUT
        )
    assert cleared.status_code == 200, cleared.text
    assert project == [{"graphName": "companions", "nodeCount": 7, "relationshipCount": 6}]
    assert all(type(r["nodeId"]) is int for r in stream)
    assert len({r["nodeId"] for r in stream}) == 7
    answered = [f"| {r['name']} | {r['score']:.3f} |" for r in read_back]
    assert "\n".join(["| name | score |", "| --- | --- |", *answered]) in section
    assert len(answered) == 3
    assert write == [{"nodePropertiesWritten": 7}]
    assert [(r["name"], r["score"]) for r in kept] == [
        (r["name"], pytest.approx(r["score"])) for r in read_back
    ]
    assert drop == [{"graphName": "companions"}]


# --- Cypher writes and their counts (REQ-670) ----------------------------------------------------


_SENTINEL = 99981


def test_cypher_create_set_and_delete_answer_the_rows_they_affected(instance):
    delete = f"MATCH (n:Users) WHERE n.id = {_SENTINEL} DELETE n"
    _cypher(instance, delete)  # a row an aborted earlier run left behind
    try:
        for statement in (
            f"CREATE (n:Users {{id: {_SENTINEL}, name: 'E2E Cypher', "
            "email: 'e2e-cypher@example.com'})",
            f"MATCH (n:Users) WHERE n.id = {_SENTINEL} SET n.name = 'E2E Cypher Updated'",
            delete,
        ):
            resp = _cypher(instance, statement)
            assert resp.status_code == 200, f"{statement}: {resp.text}"
            body = resp.json()
            assert "error" not in body, body
            assert body["type"] == "cypher", body
            assert body["affected_rows"] == 1, f"{statement}: {body}"
    finally:
        _cypher(instance, delete)


# --- Schema version (REQ-537) --------------------------------------------------------------------


def test_the_schema_version_is_the_boot_id_and_the_rebuild_counter(instance):
    first = httpx.get(f"{instance.url}/data/schema-version", timeout=_TIMEOUT)
    assert first.status_code == 200, first.text
    version = first.json()["version"]
    # The boot id is a UUID written as its 32 hex digits (uuid4().hex).
    assert re.fullmatch(r"[0-9a-f]{32}-\d+", version), version
    # No rebuild between the two reads: the same version.
    second = httpx.get(f"{instance.url}/data/schema-version", timeout=_TIMEOUT)
    assert second.json()["version"] == version


# --- Unauthenticated endpoints (REQ-539, REQ-594) ------------------------------------------------


def test_health_answers_with_no_credentials_on_get_and_head(instance):
    got = httpx.get(f"{instance.url}/health", timeout=_TIMEOUT)
    assert got.status_code == 200, got.text
    assert "status" in got.json(), got.json()
    assert httpx.head(f"{instance.url}/health", timeout=_TIMEOUT).status_code == 200


def test_setup_status_answers_with_no_credentials(instance):
    resp = httpx.get(f"{instance.url}/setup/status", timeout=_TIMEOUT)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert "needs_setup" in body and "demo_mode" in body, body


@pytest.mark.parametrize("path", ["/openapi.json", "/docs"])
def test_the_api_description_needs_no_credentials(instance, path):
    resp = httpx.get(f"{instance.url}{path}", timeout=_TIMEOUT)
    assert resp.status_code not in (401, 403), resp.text


# --- REST and SSE reads of a table (REQ-219, REQ-222) --------------------------------------------


def test_rest_reads_a_table_as_a_json_list_and_honours_limit(instance):
    every = httpx.get(f"{instance.url}/data/rest/pet-store/pets", timeout=_TIMEOUT)
    assert every.status_code == 200, every.text
    rows = every.json()["data"]
    assert rows and all(isinstance(r, dict) for r in rows), rows
    page = httpx.get(
        f"{instance.url}/data/rest/pet-store/pets",
        params={"limit": 2, "offset": 0},
        timeout=_TIMEOUT,
    )
    assert page.status_code == 200, page.text
    assert len(page.json()["data"]) == 2, page.json()


def test_a_table_subscription_is_an_event_stream(instance):
    """The stream never closes on its own (a keepalive loop): its first chunk is read and the
    connection dropped. It opens with a keepalive comment or an event."""
    with httpx.stream("GET", f"{instance.url}/data/subscribe/pets", timeout=_TIMEOUT) as resp:
        assert resp.status_code == 200, resp.read()
        assert "text/event-stream" in resp.headers["content-type"], dict(resp.headers)
        first = next(resp.iter_text())
    assert re.match(r"[:\s]|data:|event:", first), first


# --- Ingest refusals (REQ-331, REQ-335) ----------------------------------------------------------


@pytest.mark.parametrize(
    "path", ["/data/ingest/nonexistent/table", "/data/ingest/csv/missing_table"]
)
def test_an_ingest_to_an_unknown_source_or_table_is_not_found(instance, path):
    resp = httpx.post(f"{instance.url}{path}", json={"test": "data"}, timeout=_TIMEOUT)
    assert resp.status_code == 404, resp.text


# --- The model's relationships (REQ-414, REQ-598) ------------------------------------------------


def test_the_demo_declares_relationships_each_with_its_columns_and_cypher_flag(instance):
    data = _admin_gql(
        instance,
        "{ relationships { id sourceTableName targetTableName sourceColumn targetColumn "
        "disableCypher } }",
    )
    relationships = data["relationships"]
    assert relationships, data
    for rel in relationships:
        assert rel["sourceTableName"] and rel["targetTableName"] and rel["sourceColumn"], rel
        assert isinstance(rel["disableCypher"], bool), rel


# --- A source's write operations as commands (REQ-1924) ------------------------------------------


_STAMP = int(time.time())
_ORDER_ID = 900000 + (_STAMP % 99999)


def _register(inst: Instance, name: str, operation: str) -> None:
    resp = httpx.post(
        f"{inst.url}/admin/actions/functions",
        headers=_ADMIN,
        json={
            "name": name,
            "sourceId": "petstore-api",
            "functionName": operation,
            "domainId": "pet-store",
            "writableBy": ["org_admin"],
        },
        timeout=_TIMEOUT,
    )
    assert resp.status_code == 200, resp.text


@pytest.fixture
def commands(instance) -> Iterator[list[str]]:
    """Names the test registers; each is removed when it ends."""
    names: list[str] = []
    yield names
    for name in names:
        httpx.delete(
            f"{instance.url}/admin/actions/functions/{name}", headers=_ADMIN, timeout=_TIMEOUT
        )


def _sql(inst: Instance, sql: str) -> httpx.Response:
    return httpx.post(f"{inst.url}/data/sql", json={"sql": sql}, headers=_ADMIN, timeout=_TIMEOUT)


def test_write_operations_are_offered_and_adding_the_source_registers_only_the_declared(instance):
    data = _admin_gql(
        instance,
        '{ availableFunctions(sourceId: "petstore-api", schemaName: "openapi") { name } }',
    )
    offered = {f["name"] for f in data["availableFunctions"]}
    assert {"placeOrder", "deleteOrder", "addPet"} <= offered, offered
    # A typed GET with no required parameter is a plain list: a table, not offered (REQ-316).
    assert not {"findPetsByStatus", "findPetsByTags"} & offered, offered
    # A GET that requires a parameter is a function returning its table's rows (REQ-1986,
    # 2026-11-16: "Every operation of a source that requires a parameter is a function").
    assert {"getPetById", "getOrderById", "getUserByName"} <= offered, offered
    # getInventory's rows are a map of integers: (status, count) rows of a typed GET with no
    # required parameter, a plain list, so a table and not offered here (REQ-316).
    assert "getInventory" not in offered, offered
    actions = httpx.get(f"{instance.url}/admin/actions", headers=_ADMIN, timeout=_TIMEOUT).json()
    # The install config declares one operation as a command, add_pet (addPet, REQ-2134), and
    # three parameterized tables with no read declared (get_order_by_id, get_pet_by_id,
    # get_user_by_name): each has its read derived at load, named as its operation and listed as
    # a command (REQ-1986, amended 2026-12-08). Nothing else of the source is registered.
    registered = sorted(
        f["functionName"] for f in actions["functions"] if f["sourceId"] == "petstore-api"
    )
    assert registered == ["addPet", "getOrderById", "getPetById", "getUserByName"], registered


def test_a_registered_operation_takes_a_json_object_and_reaches_the_remote_unchanged(
    instance, commands
):
    place, cancel = f"itest_place_order_{_STAMP}", f"itest_delete_order_{_STAMP}"
    for name, operation in ((place, "placeOrder"), (cancel, "deleteOrder")):
        _register(instance, name, operation)
        commands.append(name)
    actions = httpx.get(f"{instance.url}/admin/actions", headers=_ADMIN, timeout=_TIMEOUT).json()
    registered = next(f for f in actions["functions"] if f["name"] == place)
    assert registered["implKind"] == "source_operation", registered
    assert [(a["name"], a["type"]) for a in registered["arguments"]] == [("body", "json")]

    # GraphQL: the command is a mutation field (domain prefix plus the convention's casing of the
    # name, which keeps the underscore before a run of digits).
    schema = httpx.post(
        f"{instance.url}/data/graphql",
        json={"query": "{ __schema { mutationType { fields { name } } } }"},
        headers=_ADMIN,
        timeout=_TIMEOUT,
    ).json()
    fields = [
        f["name"]
        for f in schema["data"]["__schema"]["mutationType"]["fields"]
        if f["name"].lower().replace("_", "").endswith(f"placeorder{_STAMP}")
    ]
    assert len(fields) == 1, fields
    # A field the pet store's spec does not declare is passed through all the same.
    order = {"id": _ORDER_ID, "petId": 7, "quantity": 2, "status": "placed", "note": "itest"}
    called = httpx.post(
        f"{instance.url}/data/graphql",
        json={
            "query": f"mutation($o: JSON) {{ {fields[0]}(body: $o) }}",
            "variables": {"o": order},
        },
        headers=_ADMIN,
        timeout=_TIMEOUT,
    )
    assert called.status_code == 200, called.text
    answer = called.json()
    assert "errors" not in answer, answer
    assert answer["data"][fields[0]] == [order]
    petstore = instance.petstore
    assert httpx.get(f"{petstore}/store/order/{_ORDER_ID}", timeout=_TIMEOUT).json() == order

    # SQL: each argument is a JSON literal; the path parameter fills the path.
    deleted = _sql(instance, f"SELECT * FROM {cancel}('{_ORDER_ID}')")
    assert deleted.status_code == 200, deleted.text
    assert httpx.get(f"{petstore}/store/order/{_ORDER_ID}", timeout=_TIMEOUT).status_code == 404


def test_the_remotes_refusal_comes_back_as_the_remote_stated_it(instance, commands):
    refused = f"itest_refused_order_{_STAMP}"
    _register(instance, refused, "placeOrder")
    commands.append(refused)
    # No order at all: the pet store refuses with 400, "No Order provided".
    resp = _sql(instance, f"SELECT * FROM {refused}('null')")
    assert resp.status_code == 422, resp.text
    body = resp.json()
    assert body["code"] == "functions.remote_refused", body
    assert body["params"]["remote_status"] == 400, body
    assert "No Order provided" in body["params"]["answer"], body


def test_a_write_cannot_be_composed_into_a_larger_statement(instance, commands):
    composed = f"itest_composed_delete_{_STAMP}"
    _register(instance, composed, "deleteOrder")
    commands.append(composed)
    resp = _sql(
        instance, f"SELECT o.id FROM (SELECT 1 AS id) o JOIN {composed}('{_ORDER_ID}') c ON true"
    )
    assert resp.status_code >= 400, resp.text
    assert "cannot be composed in a query, a view or a materialized view" in resp.text


# --- Export of the demo's graph into Neo4j (REQ-713..720, REQ-797) -------------------------------

#: The backend serves four /data/cypher requests at a time; more only queue server-side.
_DISCOVERY_CONCURRENCY = 4
#: Rows read of each label and relationship type: every label and type reaching Neo4j is the
#: point, not every row (unbounded, the model's own catalog alone is tens of thousands of nodes).
_DISCOVERY_ROWS = 25
#: Relationship types queried per wave, until a wave yields an edge.
_REL_WAVE = 25
_EXPORT_BATCH = 200


def _neo4j_url() -> str:
    return f"http://localhost:{os.environ['NEO4J_HTTP_PORT']}"


def _neo4j_tx(statements: list[str]) -> dict:
    resp = httpx.post(
        f"{_neo4j_url()}/db/neo4j/tx/commit",
        json={"statements": [{"statement": s} for s in statements]},
        headers={"Accept": "application/json"},
        timeout=_TIMEOUT,
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["errors"] == [], body["errors"]
    return body


def _wait_for_neo4j(deadline_s: float = 90.0) -> None:
    """The transactional endpoint, not the discovery root: the root answers before the database
    accepts queries, and an export in that window is a 502."""
    deadline = time.monotonic() + deadline_s
    while True:
        try:
            if httpx.post(
                f"{_neo4j_url()}/db/neo4j/tx/commit", json={"statements": []}, timeout=10
            ).is_success:
                return
        except httpx.TransportError:
            pass  # not listening yet: the deadline below decides
        assert time.monotonic() < deadline, f"Neo4j at {_neo4j_url()} not ready in {deadline_s}s"
        time.sleep(1.5)


def _rows_or_none(inst: Instance, query: str) -> list[dict] | None:
    """A label or type whose read needs a parameter (a required native filter) is refused, and
    not exported."""
    resp = _cypher(inst, query)
    if resp.status_code != 200:
        return None
    body = resp.json()
    return None if "error" in body else body["rows"]


def _collect(rows: list[dict], nodes: dict[Any, dict], edges: dict[Any, dict]) -> None:
    def node(n: dict) -> None:
        nodes.setdefault(n["id"], {k: n[k] for k in ("id", "label", "tableLabel", "properties")})

    for row in rows:
        for value in row.values():
            if not isinstance(value, dict):
                continue
            if {"identity", "startNode", "endNode"} <= value.keys():
                edges[value["identity"]] = {
                    "id": value["identity"],
                    "start": value["start"],
                    "end": value["end"],
                    "type": value["type"],
                    "startNodeLabel": value["startNode"]["tableLabel"],
                    "endNodeLabel": value["endNode"]["tableLabel"],
                    "startLabel": value["startNode"]["label"],
                    "endLabel": value["endNode"]["label"],
                    "properties": value["properties"],
                }
                node(value["startNode"])
                node(value["endNode"])
            elif "tableLabel" in value and isinstance(value.get("id"), int):
                node(value)


def _export(inst: Instance, nodes: list[dict], edges: list[dict]) -> list:
    resp = httpx.post(
        f"{inst.url}/data/neo4j-export",
        json={
            "url": _neo4j_url(),
            "username": "neo4j",
            "password": "neo4j",
            "database": "neo4j",
            "nodes": nodes,
            "edges": edges,
        },
        headers=_ADMIN,
        timeout=_TIMEOUT,
    )
    assert resp.status_code == 200, resp.text
    return resp.json()["errors"]


@pytest.mark.requires_neo4j
def test_the_demo_graph_exports_into_a_neo4j_server(instance):
    _wait_for_neo4j()
    _neo4j_tx(["MATCH (n) DETACH DELETE n"])

    schema = httpx.get(f"{instance.url}/data/graph-schema", headers=_ADMIN, timeout=_TIMEOUT)
    assert schema.status_code == 200, schema.text
    labels = [n["label"].split(":")[1] for n in schema.json()["node_labels"]]
    assert labels, schema.json()
    nodes: dict[Any, dict] = {}
    edges: dict[Any, dict] = {}
    with ThreadPoolExecutor(_DISCOVERY_CONCURRENCY) as pool:
        for rows in pool.map(
            lambda label: _rows_or_none(
                instance, f"MATCH (n:{label}) RETURN n LIMIT {_DISCOVERY_ROWS}"
            ),
            labels,
        ):
            if rows is not None:
                _collect(rows, nodes, edges)
        rel_types = schema.json()["relationship_types"]
        for at in range(0, len(rel_types), _REL_WAVE):
            if edges:
                break
            for rows in pool.map(
                lambda rel: _rows_or_none(
                    instance,
                    f"MATCH (a:{rel['source']})-[r:{rel['type']}]->(b:{rel['target']}) "
                    f"RETURN a, r, b LIMIT {_DISCOVERY_ROWS}",
                ),
                rel_types[at : at + _REL_WAVE],
            ):
                if rows is not None:
                    _collect(rows, nodes, edges)
    exported_nodes, exported_edges = list(nodes.values()), list(edges.values())
    assert exported_nodes, "the demo's graph answered no nodes"
    assert exported_edges, "the demo's graph answered no edges"

    # Nodes in batches, then the edges alone (REQ-720, REQ-795): one transaction per batch.
    errors: list = []
    for i in range(0, len(exported_nodes), _EXPORT_BATCH):
        errors += _export(instance, exported_nodes[i : i + _EXPORT_BATCH], [])
    errors += _export(instance, [], exported_edges)
    assert errors == [], errors

    counts = _neo4j_tx(
        ["MATCH (n) RETURN count(n) AS nodeCount", "MATCH ()-[r]->() RETURN count(r) AS relCount"]
    )
    node_count = counts["results"][0]["data"][0]["row"][0]
    rel_count = counts["results"][1]["data"][0]["row"][0]
    # MERGE deduplicates on _provisa_id within a label, so Neo4j holds at most what was exported.
    assert 0 < node_count <= len(exported_nodes), (node_count, len(exported_nodes))
    assert rel_count == len(exported_edges), (rel_count, len(exported_edges))
