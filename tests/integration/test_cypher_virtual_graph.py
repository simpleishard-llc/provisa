# Copyright (c) 2026 Kenneth Stott
# Canary: 7c2f9d10-4b8e-4f35-a6d1-93e0b5c7f248
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2168 (amended 2026-12-25): a path collapsed to one virtual relationship, over HTTP and Bolt,
on DuckDB and on PostgreSQL as the engine: the pets are one source and the staff another, so each
statement is the engine's.

A pet reaches the employee who cares for its breed through the breed and an assignment. One role
reads everything; the other reads each employee's email masked, and no salary. Each answer holds
the edge, its ends and its properties as the role reads them; no table, no graph session and no
node number gains anything by it.
"""

# Requirements: REQ-2168, REQ-041, REQ-039, REQ-2176

from __future__ import annotations

import os
from typing import Any

import httpx
import pytest
import sqlalchemy as sa

from tests.embedded_pg import start_local_postgres
from tests.integration.worker_boot_harness import WorkerBoot, _config

pytestmark = [pytest.mark.integration]

_PG_HOST = os.environ.get("PG_HOST", "localhost")
_PG_PORT = int(os.environ.get("PG_PORT", "5432"))
_ALL, _MASKED = "all_reader", "masked_reader"
_BOTH = [_ALL, _MASKED]
_MASK = "***"
_STAFF = "staff-pg"

_SETUP = (
    "CREATE TABLE public.breeds (id integer PRIMARY KEY, name text)",
    "CREATE TABLE public.pets (id integer PRIMARY KEY, name text, breed_id integer)",
    "CREATE TABLE public.employees (id integer PRIMARY KEY, name text, email text, salary integer)",
    "CREATE TABLE public.assignments "
    "(id integer PRIMARY KEY, breed_id integer, employee_id integer, duty text)",
    "INSERT INTO public.breeds VALUES (1, 'collie'), (2, 'siamese')",
    "INSERT INTO public.pets VALUES (1, 'rex', 1), (2, 'fido', 1), (3, 'tom', 2)",
    "INSERT INTO public.employees VALUES (1, 'ada', 'ada@x', 9001), (2, 'bo', 'bo@x', 9002)",
    "INSERT INTO public.assignments VALUES (1, 1, 1, 'walk'), (2, 2, 2, 'feed')",
)
_TABLES = ("breeds", "pets", "employees", "assignments")
#: Each pet and the one who cares for its breed.
_CARED = {("rex", "ada"), ("fido", "ada"), ("tom", "bo")}

_PATH = (
    "MATCH (p:Store:Pets)-[:OF_BREED]->(:Store:Breeds)<-[:FOR_BREED]-(a:Store:Assignments)"
    "-[:BY_EMPLOYEE]->(e:Store:Employees) "
)
_EDGE = "apoc.create.vRelationship(p, 'CARED_FOR_BY', {duty: a.duty, contact: e.email}, e)"
_STATEMENTS = {
    "return": _PATH + f"RETURN p, e, {_EDGE} AS r",
    # The requirement's own statement: no label on an end or a middle.
    "bare": "MATCH (p)-[:OF_BREED]->()<-[:FOR_BREED]-(a)-[:BY_EMPLOYEE]->(e) "
    f"RETURN p, e, {_EDGE} AS r",
    "with": _PATH + f"WITH p, e, {_EDGE} AS r RETURN p, e, r",
    "collect": _PATH + f"RETURN p, e, collect({_EDGE}) AS r",
    "with_collect": _PATH + f"WITH e, collect({_EDGE}) AS made UNWIND made AS r "
    "RETURN startNode(r) AS p, e, r",
    "procedure": _PATH
    + "CALL apoc.create.vRelationship(p, 'CARED_FOR_BY', {duty: a.duty, contact: e.email}, e) "
    "YIELD rel RETURN p, e, rel AS r",
}


def _table(name: str, columns: dict[str, str]) -> dict:
    made = []
    for column, kind in columns.items():
        one: dict[str, Any] = {
            "name": column,
            "data_type": kind,
            "visible_to": [_ALL] if column == "salary" else _BOTH,
            "is_primary_key": column == "id",
        }
        if column == "email":
            one["masks"] = [
                {"to": [_ALL], "mask": None},
                {"mask": {"type": "constant", "value": _MASK}},
            ]
        made.append(one)
    return {
        "source_id": "sales-pg" if name in ("breeds", "pets") else _STAFF,
        "domain_id": "store",
        "schema": "public",
        "table": name,
        "columns": made,
    }


def _relationship(alias: str, source: str, column: str, target: str) -> dict:
    return {
        "id": f"{source}-{alias}",
        "alias": alias,
        "source_table_id": source,
        "source_column": column,
        "target_table_id": target,
        "target_column": "id",
        "cardinality": "many-to-one",
    }


@pytest.fixture(scope="module", params=["duckdb", "pg"])
def server(request):
    env = {"PROVISA_REDIRECT_ENABLED": "false"}
    store = None
    if request.param == "pg":
        # The engine's own PostgreSQL, its replicas' store too: it reaches the sources through
        # postgres_fdw.
        store = start_local_postgres(fdws=True)
        env |= {"PROVISA_ENGINE_URL": store.dsn(), "PROVISA_MATERIALIZE_URL": store.dsn()}
    try:
        yield from _launched(request.param, env)
    finally:
        if store is not None:
            store.stop()


def _launched(engine_name: str, env: dict[str, str]):
    boot = WorkerBoot(
        1,
        pg_host=_PG_HOST,
        pg_port=_PG_PORT,
        engine=engine_name,
        env=env,
    )
    text, whole = "varchar", "integer"
    (source,) = _config(_PG_HOST, _PG_PORT, boot.database)["sources"]
    boot._extra_config = {
        "sources": [source, {**source, "id": _STAFF}],
        "domains": [{"id": "store", "description": "The pet store"}],
        "tables": [
            _table("breeds", {"id": whole, "name": text}),
            _table("pets", {"id": whole, "name": text, "breed_id": whole}),
            _table("employees", {"id": whole, "name": text, "email": text, "salary": whole}),
            _table(
                "assignments",
                {"id": whole, "breed_id": whole, "employee_id": whole, "duty": text},
            ),
        ],
        "relationships": [
            _relationship("OF_BREED", "pets", "breed_id", "breeds"),
            _relationship("FOR_BREED", "assignments", "breed_id", "breeds"),
            _relationship("BY_EMPLOYEE", "assignments", "employee_id", "employees"),
        ],
        "roles": [
            {
                "description": "Test role.",
                "id": role,
                "capabilities": ["query_development", "full_results"],
                "domain_access": ["store"],
            }
            for role in _BOTH
        ],
    }
    boot.create_database()
    try:
        engine = sa.create_engine(boot.url, isolation_level="AUTOCOMMIT")
        with engine.connect() as conn:
            for statement in _SETUP:
                conn.execute(sa.text(statement))
        engine.dispose()
        boot.start()
        boot.wait_all_ready(timeout=300)
        yield boot
    finally:
        boot.cleanup()


def _http(boot: WorkerBoot, role: str, query: str) -> dict:
    answer = httpx.post(
        f"http://127.0.0.1:{boot.ports['http']}/data/cypher",
        json={"query": query},
        headers={"X-Provisa-Role": role},
        timeout=120,
    )
    assert answer.status_code == 200, answer.text
    return answer.json()


def _values(node: dict) -> list:
    return list(node["properties"].values())


def _contact(role: str, employee: str) -> str:
    return _MASK if role == _MASKED else f"{employee}@x"


@pytest.mark.parametrize("role", _BOTH)
@pytest.mark.parametrize("name", _STATEMENTS)
def test_http_answers_the_collapsed_path(server, name, role):
    for _ in range(3):  # made, then as the server keeps it
        body = _http(server, role, _STATEMENTS[name])
        found = set()
        for row in body["rows"]:
            (edge,) = row["r"] if name == "collect" else [row["r"]]
            pet, employee = row["p"], row["e"]
            found.add((pet["properties"]["name"], employee["properties"]["name"]))
            assert edge["type"] == "CARED_FOR_BY"
            assert edge["virtual"] is True
            assert (edge["start"], edge["end"]) == (pet["id"], employee["id"])
            assert (edge["startNode"], edge["endNode"]) == (pet, employee)
            assert edge["properties"]["contact"] == _contact(role, employee["properties"]["name"])
            assert set(edge["properties"]) == {"duty", "contact"}
            # Its own number: not a registered one's, nor a graph session's.
            assert -(2**53) <= edge["identity"] <= -(2**52)
        assert found == _CARED
        said = str(body)
        if role == _MASKED:
            assert "@x" not in said and "salary" not in said, said
            assert not {9001, 9002} & {v for r in body["rows"] for v in _values(r["e"])}


@pytest.mark.parametrize("role", _BOTH)
@pytest.mark.parametrize("name", _STATEMENTS)
def test_bolt_answers_the_collapsed_path(server, name, role):
    from neo4j import GraphDatabase

    with GraphDatabase.driver(
        f"bolt://127.0.0.1:{server.ports['bolt']}", auth=(role, "")
    ) as driver:
        with driver.session() as session:
            asked = [list(session.run(_STATEMENTS[name])) for _ in range(3)]
    for records in asked:  # made, then as the server keeps it
        _drawn(records, name, role)


def _drawn(records: list, name: str, role: str) -> None:
    from neo4j.graph import Relationship

    found = set()
    for record in records:
        (edge,) = record["r"] if name == "collect" else [record["r"]]
        assert isinstance(edge, Relationship)
        assert edge.start_node is not None and edge.end_node is not None
        assert edge.type == "CARED_FOR_BY"
        # A client draws it between the two nodes beside it, by their identities.
        assert edge.start_node.element_id == record["p"].element_id
        assert edge.end_node.element_id == record["e"].element_id
        assert edge["contact"] == _contact(role, record["e"]["name"])
        assert "salary" not in dict(record["e"]) or role == _ALL
        found.add((record["p"]["name"], record["e"]["name"]))
    assert found == _CARED


@pytest.mark.parametrize("role", _BOTH)
def test_virtual_nodes_stand_as_ends_and_alone(server, role):
    body = _http(
        server,
        role,
        _PATH + "WITH p, apoc.create.vNode(['Carer', 'Staff'], {contact: e.email}) AS c "
        "RETURN p, c, apoc.create.vRelationship(p, 'CARED_FOR_BY', {}, c) AS r",
    )
    assert len(body["rows"]) == 3
    for row in body["rows"]:
        assert row["r"]["end"] == row["c"]["id"]
        assert (row["c"]["labels"], row["c"]["virtual"]) == (["Carer", "Staff"], True)
    contacts = {row["c"]["properties"]["contact"] for row in body["rows"]}
    assert contacts == ({_MASK} if role == _MASKED else {"ada@x", "bo@x"})
    alone = _http(server, role, "CALL apoc.create.vNodes(['A'], [{x: 1}, {x: 2}]) YIELD node")
    assert [row["node"]["properties"] for row in alone["rows"]] == [{"x": 1}, {"x": 2}]


@pytest.mark.parametrize("role", _BOTH)
def test_a_paths_elements_in_turn(server, role):
    query = (
        "MATCH q = (p:Store:Pets)-[:OF_BREED]->(b:Store:Breeds) WHERE p.name = 'rex' "
        "RETURN p, b, apoc.path.elements(q) AS parts"
    )
    for _ in range(3):  # made, then as the server keeps it
        (row,) = _http(server, role, query)["rows"]
        pet, edge, breed = row["parts"]
        assert (pet["id"], breed["id"]) == (row["p"]["id"], row["b"]["id"])
        assert (edge["type"], edge["start"], edge["end"]) == ("OF_BREED", pet["id"], breed["id"])


def _counted(boot: WorkerBoot) -> dict[str, int]:
    """The rows of every table of the launch's database, the model's and the control plane's, that
    a write of a node or relationship could reach."""
    engine = sa.create_engine(boot.url)
    with engine.connect() as conn:
        named = conn.execute(
            sa.text(
                "SELECT quote_ident(table_schema) || '.' || quote_ident(table_name) "
                "FROM information_schema.tables WHERE table_type = 'BASE TABLE' "
                "AND (table_name = ANY(:model) OR table_name LIKE '%node%' "
                "OR table_name LIKE '%rel%' OR table_name LIKE '%graph%')"
            ),
            {"model": list(_TABLES)},
        ).scalars()
        counts = {t: conn.execute(sa.text(f"SELECT count(*) FROM {t}")).scalar_one() for t in named}
    engine.dispose()
    return counts


def test_nothing_is_written(server):
    """No row of the model, no number of a node or relationship, and no object of the caller's
    graph session: a read that matches its label or type finds none."""
    _http(server, _ALL, _PATH + "RETURN p, e")  # its nodes are numbered
    before = _counted(server)
    assert {t.split(".")[-1] for t in before} >= set(_TABLES)
    for query in _STATEMENTS.values():
        _http(server, _ALL, query)
    _http(server, _ALL, "RETURN apoc.create.vNode(['Carer'], {name: 'x'}) AS n")
    assert _counted(server) == before
    for query, name in (
        ("MATCH (n:Carer) RETURN n", "Carer"),
        ("MATCH ()-[r:CARED_FOR_BY]->() RETURN r", "CARED_FOR_BY"),
    ):
        after = httpx.post(
            f"http://127.0.0.1:{server.ports['http']}/data/cypher",
            json={"query": query},
            headers={"X-Provisa-Role": _ALL},
            timeout=120,
        )
        # Nothing has the label or the type: the statement names one that is not there.
        assert after.status_code == 400, after.text
        assert f":{name}" in after.text
