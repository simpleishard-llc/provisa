# Copyright (c) 2026 Kenneth Stott
# Canary: 1f0395bb-a52f-40b2-9998-29334a31781e
# Canary: placeholder
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A Class is read without its parameterized tables (REQ-1986), by a real server over real rows on
each engine: the Class order, grounded in a table and in a lookup that requires an order id, is read
and counted in SQL, Cypher and GraphQL; the Class refund, grounded in a lookup alone, is not offered
and says why; and the graph page's total of node labels is a number."""

# Requirements: REQ-1986, REQ-2163, REQ-392

from __future__ import annotations

import os
from typing import Any

import httpx
import pytest
import pytest_asyncio

from tests import source_login

pytestmark = [pytest.mark.integration, pytest.mark.asyncio(loop_scope="session")]

_ORG = "class_parameters_e2e"
_CONFIG = "tests/fixtures/class_parameters_config.yaml"
_SCHEMA = "class_parameters_e2e"
_ORDERS = [{"_source_table": "shop.orders"}] * 3


async def _run(*statements: str) -> None:
    import asyncpg

    conn = await asyncpg.connect(
        host=os.environ["PG_HOST"],
        port=int(os.environ["PG_PORT"]),
        user=os.environ["PG_USER"],
        password=os.environ["PG_PASSWORD"],
        database=os.environ["PG_DATABASE"],
        timeout=15,
    )
    try:
        for statement in statements:
            await conn.execute(statement)
    finally:
        await conn.close()


async def _seed() -> None:
    await _run(
        f"DROP SCHEMA IF EXISTS {_SCHEMA} CASCADE",
        f"CREATE SCHEMA {_SCHEMA}",
        # REQ-2387: its source signs in as the source login, which this schema is opened to.
        *source_login.grant_statements(_SCHEMA),
        f"CREATE TABLE {_SCHEMA}.orders (id int PRIMARY KEY, status text)",
        f"CREATE TABLE {_SCHEMA}.order_by_id (id int PRIMARY KEY, status text, _nf_order_id int)",
        f"CREATE TABLE {_SCHEMA}.refund_by_id (id int PRIMARY KEY, _nf_refund_id int)",
        f"INSERT INTO {_SCHEMA}.orders VALUES (1, 'placed'), (2, 'placed'), (3, 'sent')",
        # Would be counted with the orders if the Class read it.
        f"INSERT INTO {_SCHEMA}.order_by_id VALUES (1, 'placed', 1)",
        f"INSERT INTO {_SCHEMA}.refund_by_id VALUES (7, 7)",
    )


@pytest_asyncio.fixture(scope="module", params=["duckdb", "pg"])
async def server(request):
    from tests.integration.isolated_server import IsolatedServer, drop_org_schema

    await _seed()
    org = f"{_ORG}_{request.param}"
    instance = IsolatedServer(org, engine=request.param, config=_CONFIG)
    instance.start()
    try:
        yield instance
    finally:
        instance.stop_process()
        await _run(f"DROP SCHEMA IF EXISTS {_SCHEMA} CASCADE")
        await drop_org_schema(org)


async def _ask(server, method: str, path: str, role: str, body: dict | None = None):
    async with httpx.AsyncClient(base_url=server.base_url, timeout=120.0) as client:
        return await client.request(method, path, json=body, headers={"X-Provisa-Role": role})


async def _sql(server, sql: str, role: str = "org_admin") -> list[dict[str, Any]]:
    resp = await _ask(server, "POST", "/data/sql", role, {"sql": sql})
    assert resp.status_code == 200, resp.text
    return resp.json()["data"]["sql"]


async def _cypher(server, query: str, role: str = "org_admin") -> list[dict[str, Any]]:
    resp = await _ask(server, "POST", "/data/cypher", role, {"query": query, "params": {}})
    assert resp.status_code == 200, resp.text
    return resp.json()["rows"]


async def _graphql_field(server, table: str) -> str | None:
    """The root field the compiler named an ontology table by, or None for one not offered."""
    resp = await _ask(server, "GET", "/data/graph-schema", "org_admin")
    assert resp.status_code == 200, resp.text
    named = [
        f["graphql_field"]
        for f in resp.json()["root_fields"]
        if (f["domain_id"], f["table_name"]) == ("ontology", table)
    ]
    return named[0] if named else None


@pytest.mark.parametrize("role", ["org_admin", "clerk"])
async def test_sql_reads_and_counts_the_class(server, role):
    assert await _sql(server, 'SELECT _source_table FROM ontology."order"', role) == _ORDERS
    (row,) = await _sql(server, 'SELECT COUNT(*) AS n FROM ontology."order"', role)
    assert row["n"] == 3


@pytest.mark.parametrize("role", ["org_admin", "clerk"])
async def test_cypher_reads_and_counts_the_class(server, role):
    assert await _cypher(server, "MATCH (n:Ontology:Order) RETURN count(n) AS n", role) == [
        {"n": 3}
    ]
    assert len(await _cypher(server, "MATCH (n:Ontology:Order) RETURN n", role)) == 3


async def test_graphql_reads_the_class(server):
    field = await _graphql_field(server, "order")
    assert field is not None
    resp = await _ask(
        server, "POST", "/data/graphql", "org_admin", {"query": f"{{ {field} {{ sourceTable }} }}"}
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert "errors" not in body, body
    assert body["data"][field] == [{"sourceTable": "shop.orders"}] * 3


async def test_a_role_served_the_lookup_alone_is_not_asked_for_its_parameter(server):
    """Its read of the Class is refused as any column it is not served is, never by the lookup's
    missing parameter; the lookup itself is read by its own name with a value."""
    resp = await _ask(
        server,
        "POST",
        "/data/sql",
        "by_id_only",
        {"sql": 'SELECT _source_table FROM ontology."order"'},
    )
    assert resp.status_code != 200, resp.text
    assert "requires the parameter" not in resp.text
    rows = await _sql(
        server, "SELECT status FROM shop.order_by_id WHERE _nf_order_id = 1", "by_id_only"
    )
    assert rows == [{"status": "placed"}]


async def test_a_class_grounded_in_a_lookup_alone_is_not_offered_and_says_why(server):
    assert await _graphql_field(server, "refund") is None
    resp = await _ask(server, "GET", "/admin/glossary/terms", "org_admin")
    assert resp.status_code == 200, resp.text
    refused = {
        t["name"]: t["class_refused"] for t in resp.json() if t["name"] in ("order", "refund")
    }
    assert refused == {
        "order": None,
        "refund": "Class 'refund' has no table that is read without a parameter: "
        "shop.refund_by_id requires refund_id",
    }


async def test_the_graph_pages_total_of_node_labels_is_a_number(server):
    resp = await _ask(server, "GET", "/data/graph-counts", "org_admin")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    uncounted = {k: e["error"] for k, e in body["label_counts"].items() if e["count"] is None}
    assert uncounted == {}
    assert body["label_counts"]["Ontology:Order"] == {"count": 3}
    assert "Ontology:Refund" not in body["label_counts"]
    assert body["node_count"] == sum(e["count"] for e in body["label_counts"].values())
