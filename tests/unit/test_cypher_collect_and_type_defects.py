# Copyright (c) 2026 Kenneth Stott
# Canary: 3f6c2b1e-8d4a-4e7f-b9a2-5c1d7e0f4a68
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Five reads answered as Neo4j answers them, over HTTP and Bolt (REQ-394): a list collected
after an ordering ``WITH``, ``type(r)`` filtering an untyped hop, a null interval, several lists
in one ``RETURN``, and one number for each relationship of an untyped hop between the same two
ids. One launch, the model of tests/unit/test_http_cypher_adapter.py: trips to orders by a key
(OF_ORDER) and through a table of links (LINKED)."""

# Requirements: REQ-394

from __future__ import annotations

import json
from typing import Any

import pytest

from tests.integration.worker_boot_harness import WorkerBoot
from tests.unit.test_http_cypher_adapter import _MODEL, _ask
from tests.unit.test_http_graphql_adapter import (
    _launched,
    postgres,  # noqa: F401 -- the fixture the server stands on
)

_ROLE = "analyst"


@pytest.fixture(scope="module")
def server(postgres):  # noqa: F811
    with _launched(postgres, "provisa_cypher_collect_type", **_MODEL) as boot:
        yield boot


def _http(boot: WorkerBoot, query: str) -> list[dict[str, Any]]:
    answer = _ask(boot, query, role=_ROLE)
    assert answer.status == 200, (query, answer)
    return json.loads(answer.body)["rows"]


def _bolt(boot: WorkerBoot, query: str) -> list[dict[str, Any]]:
    from neo4j import GraphDatabase

    uri = f"bolt://127.0.0.1:{boot.ports['bolt']}"
    with GraphDatabase.driver(uri, auth=(_ROLE, "")) as driver, driver.session() as session:
        return [row.data() for row in session.run(query)]


_PROTOCOLS = pytest.mark.parametrize("ask", [_http, _bolt], ids=["http", "bolt"])


@_PROTOCOLS
def test_a_list_collected_after_an_ordering_with_holds_every_node(server, ask):
    nodes = [row["o"] for row in ask(server, "MATCH (o:Orders) RETURN o ORDER BY o.id")]
    assert len(nodes) == 2
    assert ask(server, "MATCH (o:Orders) WITH o ORDER BY o.id RETURN collect(o) AS c") == [
        {"c": nodes}
    ]
    assert ask(server, "MATCH (o:Orders) RETURN collect(o.id) AS c") in (
        [{"c": [1, 2]}],
        [{"c": [2, 1]}],
    )
    # A node of any label a WITH carries.
    every = [row["n"] for row in ask(server, "MATCH (n) WHERE n.region IS NOT NULL RETURN n")]
    assert every
    (row,) = ask(server, "MATCH (n) WHERE n.region IS NOT NULL WITH n RETURN collect(n) AS c")
    assert sorted(row["c"], key=repr) == sorted(every, key=repr)


@_PROTOCOLS
def test_type_of_an_untyped_hop_filters_it_to_that_type(server, ask):
    def held(query: str) -> list[Any]:
        # The relationship itself: an untyped hop's ends carry no _id (another matter).
        edges = [row["r"] for row in ask(server, query)]
        return [
            (r["identity"], r["type"], r["properties"]) if isinstance(r, dict) else r[1]
            for r in edges
        ]

    typed = held("MATCH (t:Trips)-[r:LINKED]->(o:Orders) RETURN r ORDER BY r.id")
    assert len(typed) == 3
    assert held("MATCH (t:Trips)-[r]->(o) WHERE type(r) = 'LINKED' RETURN r ORDER BY r.id") == typed


@_PROTOCOLS
def test_a_null_interval_is_answered_null(server, ask):
    rows = ask(server, "MATCH (p:Parcels) RETURN p.id AS id, p.held AS held ORDER BY p.id")
    assert [row["id"] for row in rows] == [1, 2, 3, 4]
    assert [row["held"] is None for row in rows] == [False, False, True, True]
    assert ask(server, "MATCH (p:Parcels) WHERE p.id = 3 RETURN p.held AS held") == [{"held": None}]


@_PROTOCOLS
def test_several_lists_are_collected_in_one_return(server, ask):
    rows = ask(
        server,
        "MATCH (o:Orders) WITH o ORDER BY o.id "
        "RETURN collect(o.id) AS ids, collect(o.region) AS regions",
    )
    assert rows == [{"ids": [1, 2], "regions": ["east", "west"]}]
    pairs = ask(
        server,
        "MATCH (t:Trips)-[:OF_ORDER]->(o:Orders) RETURN collect(t.id) AS t, collect(o.id) AS o",
    )
    assert [sorted(zip(row["t"], row["o"])) for row in pairs] == [[(1, 1), (2, 2)]]
    hops = ask(server, "MATCH (t:Trips)-[:OF_ORDER]->(o:Orders) RETURN t, o ORDER BY t.id")
    assert len(hops) == 2
    (nodes,) = ask(
        server, "MATCH (t:Trips)-[:OF_ORDER]->(o:Orders) RETURN collect(t) AS t, collect(o) AS o"
    )
    assert sorted(zip(nodes["t"], nodes["o"]), key=repr) == sorted(
        ((h["t"], h["o"]) for h in hops), key=repr
    )
    # Two nodes a WITH carries, in its order.
    assert ask(
        server,
        "MATCH (t:Trips)-[:OF_ORDER]->(o:Orders) WITH t, o ORDER BY t.id "
        "RETURN collect(t) AS t, collect(o) AS o",
    ) == [{"t": [h["t"] for h in hops], "o": [h["o"] for h in hops]}]
    orders = [row["o"] for row in ask(server, "MATCH (o:Orders) RETURN o ORDER BY o.id")]
    assert ask(
        server, "MATCH (o:Orders) WITH o ORDER BY o.id RETURN collect(o) AS a, collect(o.id) AS b"
    ) == [{"a": orders, "b": [1, 2]}]


def _http_edges(boot: WorkerBoot, query: str) -> list[tuple[str, Any]]:
    return [(row["r"]["type"], row["r"]["identity"]) for row in _http(boot, query)]


def _bolt_edges(boot: WorkerBoot, query: str) -> list[tuple[str, Any]]:
    from neo4j import GraphDatabase

    uri = f"bolt://127.0.0.1:{boot.ports['bolt']}"
    with GraphDatabase.driver(uri, auth=(_ROLE, "")) as driver, driver.session() as session:
        return [(record["r"].type, record["r"].element_id) for record in session.run(query)]


@pytest.mark.parametrize("edges", [_http_edges, _bolt_edges], ids=["http", "bolt"])
def test_each_relationship_of_an_untyped_hop_has_its_own_number(server, edges):
    typed = [
        edge
        for kind in ("OF_ORDER", "LINKED")
        for edge in edges(server, f"MATCH (t:Trips)-[r:{kind}]->(o:Orders) RETURN r")
    ]
    assert len(typed) == 5
    untyped = edges(server, "MATCH (t:Trips)-[r]->(o) RETURN r")
    assert sorted(untyped, key=repr) == sorted(typed, key=repr)
    assert len({number for _, number in untyped}) == len(untyped)
