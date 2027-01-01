# Copyright (c) 2026 Kenneth Stott
# Canary: 6c71a0ac-9653-4e5d-889e-40162591da27
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Integration: a hop's ends, its relationship and its path carry every property the role is served
and nothing else, over HTTP and Bolt.

An end that is part of the answer carries every property its type has, on types the statement never
names. For a role with a hidden column on one type, a masked column on another and a row rule, the
statement is answered, the hidden column is in no node, relationship or path, the masked value is
the masked one, and a row outside the rule is no node, no end and no step of a path.
"""

# Requirements: REQ-039, REQ-041, REQ-263, REQ-350

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from typing import Any, NamedTuple

import pytest
import sqlalchemy as sa

from tests.integration.worker_boot_harness import WorkerBoot

pytestmark = [pytest.mark.integration]

_PG_HOST = os.environ.get("PG_HOST", "localhost")
_PG_PORT = int(os.environ.get("PG_PORT", "5432"))
_CLERK = "clerk"
_ALL = "all_reader"
_BOTH = [_CLERK, _ALL]
_MASK = "***"

# id, name, region, ssn, boss_id: the clerk's row rule serves region 'east' alone, and no ssn.
_PEOPLE = [
    (1, "ann", "east", "SSN-1", None),
    (2, "bo", "east", "SSN-2", 1),
    (3, "cy", "west", "SSN-3", 2),
    (4, "di", "east", "SSN-4", 3),
]
# id, person_id, email: the clerk reads each email masked.
_PARCELS = [(10, 1, "a@x"), (11, 3, "c@x"), (12, 2, "b@x")]


def _column(name: str, kind: str, visible_to: list[str], **more: Any) -> dict:
    return {
        "name": name,
        "data_type": kind,
        "visible_to": visible_to,
        "is_primary_key": name == "id",
        **more,
    }


def _table(name: str, columns: list[dict]) -> dict:
    return {
        "source_id": "sales-pg",
        "domain_id": "sales",
        "schema": "public",
        "table": name,
        "columns": columns,
    }


def _relationship(name: str, source: str, column: str) -> dict:
    return {
        "id": f"{source}-{name}",
        "source_table_id": source,
        "source_column": column,
        "target_table_id": "people",
        "target_column": "id",
        "cardinality": "many-to-one",
        "graphql_alias": name,
    }


@pytest.fixture(scope="module")
def server():
    boot = WorkerBoot(
        1,
        pg_host=_PG_HOST,
        pg_port=_PG_PORT,
        extra_config={
            "tables": [
                _table(
                    "people",
                    [
                        _column("id", "integer", _BOTH),
                        _column("name", "varchar", _BOTH),
                        _column("region", "varchar", _BOTH),
                        _column("ssn", "varchar", [_ALL]),
                        _column("boss_id", "integer", _BOTH),
                    ],
                ),
                _table(
                    "parcels",
                    [
                        _column("id", "integer", _BOTH),
                        _column("person_id", "integer", _BOTH),
                        _column(
                            "email",
                            "varchar",
                            _BOTH,
                            masks=[
                                {"to": [_ALL], "mask": None},
                                {"mask": {"type": "constant", "value": _MASK}},
                            ],
                        ),
                    ],
                ),
            ],
            "relationships": [
                _relationship("boss", "people", "boss_id"),
                _relationship("owner", "parcels", "person_id"),
            ],
            "roles": [
                {
                    "description": "Test role.",
                    "id": role,
                    "capabilities": ["query_development", "full_results"],
                    "domain_access": ["sales"],
                }
                for role in _BOTH
            ],
            "rls_rules": [
                {
                    "description": "Test rule.",
                    "table_id": "people",
                    "role_id": _CLERK,
                    "filter": "region = 'east'",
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
                    "CREATE TABLE public.people (id integer PRIMARY KEY, name text, region text, "
                    "ssn text, boss_id integer)"
                )
            )
            conn.execute(
                sa.text(
                    "CREATE TABLE public.parcels (id integer PRIMARY KEY, person_id integer, "
                    "email text)"
                )
            )
            for row in _PEOPLE:
                conn.execute(
                    sa.text("INSERT INTO public.people VALUES (:a, :b, :c, :d, :e)"),
                    dict(zip("abcde", row)),
                )
            for row in _PARCELS:
                conn.execute(
                    sa.text("INSERT INTO public.parcels VALUES (:a, :b, :c)"),
                    dict(zip("abc", row)),
                )
        engine.dispose()
        boot.start()
        boot.wait_all_ready(timeout=300)
        yield boot
    finally:
        boot.cleanup()


class _Held(NamedTuple):
    """What an answer holds: each node's properties and each relationship's, wherever they are."""

    nodes: list[dict]
    rels: list[dict]
    raw: str


def _http(boot, role: str, statement: str) -> _Held:
    req = urllib.request.Request(
        f"http://127.0.0.1:{boot.ports['http']}/data/cypher",
        data=json.dumps({"query": statement}).encode(),
        headers={"Content-Type": "application/json", "x-provisa-role": role},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            rows = json.loads(resp.read().decode())["rows"]
    except urllib.error.HTTPError as exc:
        raise AssertionError(f"{statement}: {exc.code} {exc.read().decode()}") from exc
    held = _Held([], [], json.dumps(rows))

    def walk(value: Any) -> None:
        if isinstance(value, dict):
            if "startNode" in value:
                held.rels.append(value["properties"])
                walk([value["startNode"], value["endNode"]])
                return
            if "label" in value and "properties" in value:
                # HTTP with no domain filter reaches the system domains too: an ontology class's
                # nodes are the same rows under its own names, judged by ``raw`` alone. Bolt's
                # database of a role (provisa_<role>) holds its business domains only.
                if value["label"].startswith("Sales:"):
                    held.nodes.append(value["properties"])
                return
            value = list(value.values())
        if isinstance(value, list):
            for item in value:
                walk(item)

    walk(rows)
    return held


def _bolt(boot, role: str, statement: str) -> _Held:
    from neo4j import GraphDatabase
    from neo4j.graph import Node, Path, Relationship

    held = _Held([], [], "")
    said: list[str] = []

    def walk(value: Any) -> None:
        if isinstance(value, Node):
            held.nodes.append(dict(value.items()))
        elif isinstance(value, Relationship):
            # Bolt gives a relationship its ends' identities alone, not the nodes.
            held.rels.append(dict(value.items()))
        elif isinstance(value, Path):
            walk([*value.nodes, *value.relationships])
        elif isinstance(value, (list, tuple)):
            for item in value:
                walk(item)
        said.append(repr(value))

    with GraphDatabase.driver(f"bolt://127.0.0.1:{boot.ports['bolt']}", auth=(role, "")) as driver:
        with driver.session() as session:
            for record in session.run(statement):
                walk(list(record.values()))
    return held._replace(raw="\n".join(said))


def _served(role: str) -> dict[int, dict]:
    """Every node the role is served, by its id, with every property it is served."""
    clerk = role == _CLERK
    nodes: dict[int, dict] = {}
    for key, name, region, ssn, boss in _PEOPLE:
        if clerk and region != "east":
            continue
        nodes[key] = {"id": key, "name": name, "region": region, "bossId": boss}
        if not clerk:
            nodes[key]["ssn"] = ssn
    for key, person, email in _PARCELS:
        nodes[key] = {"id": key, "personId": person, "email": _MASK if clerk else email}
    # A null property is no property.
    return {k: {p: v for p, v in n.items() if v is not None} for k, n in nodes.items()}


# Each statement, and the ids of the nodes each role's answer holds.
_EVERY = {_CLERK: {1, 2, 4, 10, 11, 12}, _ALL: {1, 2, 3, 4, 10, 11, 12}}
_IN_HOP = {_CLERK: {1, 2, 10, 12}, _ALL: {1, 2, 3, 4, 10, 11, 12}}
_STARTS = {_CLERK: {2, 10, 12}, _ALL: {2, 3, 4, 10, 11, 12}}
_FROM_PARCELS = {_CLERK: {1, 2, 10, 12}, _ALL: {1, 2, 3, 10, 11, 12}}
_FROM_PEOPLE = {_CLERK: {1, 2}, _ALL: {1, 2, 3, 4}}

_READS = [
    ("MATCH (n) RETURN n", _EVERY),
    ("MATCH (n)-[r]->(m) RETURN r", _IN_HOP),
    ("MATCH (n)-[r]->(m) RETURN n", _STARTS),
    ("MATCH (n)-[r]->(m) RETURN n, r, m", _IN_HOP),
    ("MATCH (n)-[r]-(m) RETURN n, r, m", _IN_HOP),
    ("MATCH (n)<-[r]-(m) RETURN m", _STARTS),
    ("MATCH p = (n)-[r]->(m) RETURN p", _IN_HOP),
    ("MATCH p = (n)-->(m) RETURN nodes(p) AS n, relationships(p) AS r", _IN_HOP),
    ("MATCH (n)-[r]->(m) WITH n AS a, r AS b, m AS c RETURN a, b, c", _IN_HOP),
    ("MATCH (a:Parcels)-[r]->(b) RETURN a, r, b", _FROM_PARCELS),
    ("MATCH (a:Parcels)-[r:IS_OWNER]->(b:People) RETURN a, r, b", _FROM_PARCELS),
    ("MATCH (n) OPTIONAL MATCH (n)-[r]->(m) RETURN n, r, m", _EVERY),
    ("MATCH (n) OPTIONAL MATCH (n)-[r]-(m) RETURN n, r, m", _EVERY),
    ("MATCH (n) OPTIONAL MATCH p = (n)-[r]->(m) RETURN n, p", _EVERY),
    # A type no relationship reaches (parcels) reads none of them backward: matched by none.
    ("MATCH (n) MATCH (n)<-[r]-(m) RETURN n, r, m", _IN_HOP),
    ("MATCH (n) OPTIONAL MATCH (n)<-[r]-(m) RETURN n, r, m", _EVERY),
    (
        "MATCH (a:Parcels) OPTIONAL MATCH (a)-[r]->(b) RETURN a, r, b",
        {_CLERK: {1, 2, 10, 11, 12}, _ALL: {1, 2, 3, 10, 11, 12}},
    ),
    (
        "MATCH (a:People) OPTIONAL MATCH (a)-[r:IS_BOSS]->(b:People) RETURN a, r, b",
        {_CLERK: {1, 2, 4}, _ALL: {1, 2, 3, 4}},
    ),
    # A node of no label a WITH carries keeps the types it may be, each joined to its own
    # relationships, as the hop with no WITH is.
    ("MATCH (n) WITH n OPTIONAL MATCH (n)-[r]->(m) RETURN n, r, m", _EVERY),
    ("MATCH (n) WITH n OPTIONAL MATCH (n)<-[r]-(m) RETURN n, r, m", _EVERY),
    ("MATCH (n) WITH n OPTIONAL MATCH (n)-[r]-(m) RETURN n, r, m", _EVERY),
    ("MATCH (n) WITH n MATCH (n)-[r]->(m) RETURN n, r, m", _IN_HOP),
    ("MATCH (n) WITH n MATCH (n)<-[r]-(m) RETURN n, r, m", _IN_HOP),
    ("MATCH (a:People)-[r:IS_BOSS*1..3]->(b:People) RETURN a, r, b", _FROM_PEOPLE),
    ("MATCH p = (a:People)-[:IS_BOSS*1..3]->(b:People) RETURN p", _FROM_PEOPLE),
    ("MATCH p = (a:Parcels)-[:IS_OWNER*1..2]->(b:People) RETURN p", _FROM_PARCELS),
]


@pytest.mark.parametrize("role", _BOTH)
@pytest.mark.parametrize("read", [_http, _bolt], ids=["http", "bolt"])
@pytest.mark.parametrize(("statement", "ids"), _READS, ids=[s for s, _ in _READS])
def test_an_answer_holds_what_the_role_is_served(server, statement, ids, read, role):
    held = read(server, role, statement)
    served = _served(role)
    if read is _bolt and statement.endswith("RETURN r"):
        assert held.rels and not held.nodes
    else:
        assert {n.get("id") for n in held.nodes} == ids[role], held.raw
    for n in held.nodes:
        assert {k: v for k, v in n.items() if k != "_id"} == served[n["id"]], held.raw
    if role == _CLERK:
        # Nowhere in the answer, whatever holds it: a relationship's properties included.
        for withheld in ("ssn", "SSN-", "@x", "west", "'cy'", '"cy"'):
            assert withheld not in held.raw, held.raw
        assert not any("ssn" in r for r in held.rels)
