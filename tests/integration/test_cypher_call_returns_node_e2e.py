# Copyright (c) 2026 Kenneth Stott
# Canary: 4a224ef9-71ec-4e86-a0f9-f1801f45794a
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2168: a node, relationship or path a CALL { } body returns is one over HTTP and over Bolt,
from one real server, read, matched on and kept once by a UNION: over one PostgreSQL source, and
with a second source beside it (DuckDB joins the two)."""

# Requirements: REQ-2168, REQ-573

from __future__ import annotations

import sqlite3
import tempfile
from collections import Counter
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest
import sqlalchemy as sa

from tests.integration.test_cypher_union_open_ends_e2e import (
    _PG_HOST,
    _PG_PORT,
    _ROLE,
    _SETUP,
    _config,
)
from tests.integration.worker_boot_harness import WorkerBoot

pytestmark = [pytest.mark.integration]

_SEEN = "(:PetStore:Pets)-[r:TREATED_BY]->(:PetStore:Vets)"

#: Each statement, and what column n answers on each row: a node's name or reason, a
#: relationship's visit, a path's length, or the value itself.
STATEMENTS = {
    "a node": ("CALL { MATCH (n:PetStore:Pets) RETURN n } RETURN n", ["Rex", "Tom"]),
    "a node's property, ordered and limited": (
        "CALL { MATCH (p:PetStore:Pets) RETURN p } RETURN p.name AS n ORDER BY n DESC LIMIT 1",
        ["Tom"],
    ),
    "a node matched on": (
        "CALL { MATCH (p:PetStore:Pets) RETURN p } "
        "MATCH (p)-[:TREATED_BY]->(n:PetStore:Vets) RETURN n",
        ["Dr A", "Dr A", "Dr B"],
    ),
    "each row's node": (
        "MATCH (p:PetStore:Pets) CALL { WITH p MATCH (p)-[:TREATED_BY]->(v:PetStore:Vets) "
        "RETURN v } RETURN v AS n",
        ["Dr A", "Dr A", "Dr B"],
    ),
    "each row's nodes, each once": (
        "MATCH (p:PetStore:Pets) CALL { WITH p MATCH (p)-[:TREATED_BY]->(v:PetStore:Vets) RETURN v "
        "UNION WITH p MATCH (p)-[]->(v) RETURN v } RETURN v AS n",
        ["Dr A", "Dr A", "Dr B"],
    ),
    "a relationship": (f"CALL {{ MATCH {_SEEN} RETURN r }} RETURN r AS n", [1, 2, 3]),
    "a node matched on, open": (
        "CALL { MATCH (p:PetStore:Pets) RETURN p } MATCH (p)-[r]->() RETURN r AS n",
        [1, 2, 3],
    ),
    "each row's relationship, open": (
        "MATCH (p:PetStore:Pets) CALL { WITH p MATCH (p)-[r]->(v) RETURN r } RETURN r AS n",
        [1, 2, 3],
    ),
    "a path": (f"CALL {{ MATCH p = {_SEEN} RETURN p }} RETURN p AS n", ["path"] * 3),
    "two sources": (
        "CALL { MATCH (n:Entities:PetValues) RETURN n UNION MATCH (n:PetStore:Pets) RETURN n "
        "UNION MATCH (n:PetStore:Pets) RETURN n } RETURN n",
        [None, "checkup", "Rex", "Tom"],
    ),
}


@pytest.fixture(scope="module")
def server() -> Iterator[WorkerBoot]:
    with tempfile.TemporaryDirectory(prefix="provisa-call-") as folder:
        values = Path(folder) / "values.sqlite"
        with sqlite3.connect(values) as con:
            con.execute("CREATE TABLE pet_values (id INTEGER PRIMARY KEY, reason TEXT)")
            con.execute("INSERT INTO pet_values VALUES (1, 'checkup'), (2, NULL)")
        con.close()
        boot = WorkerBoot(
            1, pg_host=_PG_HOST, pg_port=_PG_PORT, env={"PROVISA_REDIRECT_ENABLED": "false"}
        )
        boot._extra_config = _config(boot.database, values)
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


def _held(properties: dict) -> object:
    """A pet's or vet's name, or an entity value's reason: none where it is null (as in Neo4j)."""
    return properties.get("name", properties.get("reason"))


@pytest.mark.parametrize("name", STATEMENTS)
def test_http_answers_what_the_body_returns(server, name):
    def said(value):
        if not isinstance(value, dict):
            return value
        if "nodes" in value:
            assert len(value["nodes"]) == 2 and len(value["edges"]) == 1, value
            return "path"
        return value["properties"]["id"] if "startNode" in value else _held(value["properties"])

    query, wanted = STATEMENTS[name]
    answer = httpx.post(
        f"http://127.0.0.1:{server.ports['http']}/data/cypher",
        json={"query": query},
        headers={"X-Provisa-Role": _ROLE},
        timeout=120,
    )
    assert answer.status_code == 200, answer.text
    assert Counter(said(row["n"]) for row in answer.json()["rows"]) == Counter(wanted), answer.text


@pytest.mark.parametrize("name", STATEMENTS)
def test_bolt_answers_what_the_body_returns(server, name):
    from neo4j import GraphDatabase
    from neo4j.graph import Node, Path as GraphPath, Relationship

    def said(value):
        if isinstance(value, GraphPath):
            assert len(value.nodes) == 2 and len(value.relationships) == 1, value
            return "path"
        if isinstance(value, Relationship):
            return value["id"]
        return _held(dict(value)) if isinstance(value, Node) else value

    query, wanted = STATEMENTS[name]
    with GraphDatabase.driver(
        f"bolt://127.0.0.1:{server.ports['bolt']}", auth=(_ROLE, "")
    ) as driver:
        with driver.session() as session:
            held = [record["n"] for record in session.run(query)]
    assert Counter(map(said, held)) == Counter(wanted), held
