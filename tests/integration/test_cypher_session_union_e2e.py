# Copyright (c) 2026 Kenneth Stott
# Canary: 0e8b4c67-2d1f-4f95-b3a8-71c9d5e6f024
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2168: in a graph session a UNION answers each node, relationship and path once, whichever
labels or type a branch reads it by, over HTTP and over Bolt, on the DuckDB and pg engines."""

# Requirements: REQ-2168, REQ-2176

from __future__ import annotations

import os
from collections import Counter
from collections.abc import Iterator
from typing import Any

import httpx
import pytest

from tests.integration.worker_boot_harness import WorkerBoot

pytestmark = [pytest.mark.integration]

_ROLE = "org_admin"
_PG_HOST = os.environ.get("PG_HOST", "localhost")
_PG_PORT = int(os.environ.get("PG_PORT", "5432"))

#: One relationship of type R from an A to a C, and a node that is both an A and a B.
_GRAPH = "CREATE (:A {x: 1})-[:R {w: 2, k: 'p'}]->(:C {x: 2}), (:A:B {x: 7})"

#: Each statement and the values its rows hold, each said by its kind and its x (a node), its w
#: (a relationship) or its nodes and relationships (a path).
_HOP = ((("node", 1), ("node", 2)), (("rel", 2),))
STATEMENTS = {
    "a hop": (
        "MATCH (a:A)-[r:R]->(b:C) RETURN a, r, b UNION MATCH (a)-[r]->(b) RETURN a, r, b",
        [(("node", 1), ("rel", 2), ("node", 2))],
    ),
    "a path of one hop": (
        "MATCH p = (a:A)-[:R]->(b:C) RETURN p UNION MATCH p = (a)-[]->(b) RETURN p",
        [(_HOP,)],
    ),
    "a path and a walk": (
        "MATCH p = (a:A)-[:R]->(b:C) RETURN p UNION MATCH p = (a)-[*1..2]->(b) RETURN p",
        [(_HOP,)],
    ),
    "a node of two labels": (
        "MATCH (n:A) RETURN n UNION MATCH (n:B) RETURN n",
        [(("node", 1),), (("node", 7),)],
    ),
}


@pytest.fixture(scope="module", params=["duckdb", "pg"])
def server(request) -> Iterator[WorkerBoot]:
    boot = WorkerBoot(
        1,
        pg_host=_PG_HOST,
        pg_port=_PG_PORT,
        engine=request.param,
        env={"PROVISA_REDIRECT_ENABLED": "false"},
    )
    boot.create_database()
    try:
        boot.start()
        boot.wait_all_ready(timeout=300)
        _http(boot, _GRAPH)
        yield boot
    finally:
        boot.cleanup()


def _http(boot: WorkerBoot, statement: str) -> dict:
    answer = httpx.post(
        f"http://127.0.0.1:{boot.ports['http']}/data/cypher",
        json={"query": statement},
        headers={"X-Provisa-Role": _ROLE},
        timeout=120,
    )
    assert answer.status_code == 200, answer.text
    return answer.json()


def _said(value: Any) -> Any:
    if "startNode" in value:
        return ("rel", value["properties"]["w"])
    if "nodes" in value:
        return tuple(map(_said, value["nodes"])), tuple(map(_said, value["edges"]))
    return ("node", value["properties"]["x"])


def _said_by_bolt(value: Any) -> Any:
    from neo4j.graph import Path, Relationship

    if isinstance(value, Path):
        return tuple(map(_said_by_bolt, value.nodes)), tuple(
            map(_said_by_bolt, value.relationships)
        )
    return ("rel", value["w"]) if isinstance(value, Relationship) else ("node", value["x"])


@pytest.mark.parametrize("name", STATEMENTS)
def test_http_answers_each_once(server, name):
    query, wanted = STATEMENTS[name]
    body = _http(server, query)
    got = [tuple(_said(row[c]) for c in body["columns"]) for row in body["rows"]]
    assert Counter(got) == Counter(wanted), body["rows"]


@pytest.mark.parametrize("name", STATEMENTS)
def test_bolt_answers_each_once(server, name):
    from neo4j import GraphDatabase

    query, wanted = STATEMENTS[name]
    address = f"bolt://127.0.0.1:{server.ports['bolt']}"
    with GraphDatabase.driver(address, auth=(_ROLE, "")) as driver, driver.session() as session:
        got = [tuple(map(_said_by_bolt, record.values())) for record in session.run(query)]
    assert Counter(got) == Counter(wanted)
