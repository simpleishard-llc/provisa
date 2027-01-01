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
and says why; and the graph page's total of node labels is a number.

A Class is read by the rights on its tables and nothing else (REQ-2163): a role holding no
glossary_read reads the same rows in SQL, Cypher, GraphQL and SPARQL, and a role served none of the
tables the Class reads reads none of them in any."""

# Requirements: REQ-1986, REQ-2163, REQ-392, REQ-2135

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
    instance = IsolatedServer(
        org,
        engine=request.param,
        config=_CONFIG,
        env={
            "PROVISA_PUBLIC_URL": "https://classes.example"
        },  # a SPARQL class's IRI starts with it
    )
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
    resp = await _ask(server, "POST", "/data/cypher", role, {"query": query, "variables": {}})
    assert resp.status_code == 200, resp.text
    return resp.json()["rows"]


async def _graphql_field(server, table: str, role: str = "org_admin") -> str | None:
    """The root field the compiler named an ontology table by, or None for one not offered."""
    resp = await _ask(server, "GET", "/data/graph-schema", role)
    assert resp.status_code == 200, resp.text
    named = [
        f["graphql_field"]
        for f in resp.json()["root_fields"]
        if (f["domain_id"], f["table_name"]) == ("ontology", table)
    ]
    return named[0] if named else None


@pytest.mark.parametrize("role", ["org_admin", "clerk", "teller"])
async def test_sql_reads_and_counts_the_class(server, role):
    assert await _sql(server, 'SELECT _source_table FROM ontology."order"', role) == _ORDERS
    (row,) = await _sql(server, 'SELECT COUNT(*) AS n FROM ontology."order"', role)
    assert row["n"] == 3


@pytest.mark.parametrize("role", ["org_admin", "clerk", "teller"])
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


def _names_source_table(prop: str) -> bool:
    return prop.replace("_", "").lower() == "sourcetable"


async def _read_class(server, language: str, role: str) -> httpx.Response:
    """The Class order's rows' tables asked for by ``role`` in ``language``, named as the model
    names them to a role that reads them."""
    if language == "sql":
        sql = 'SELECT _source_table AS s FROM ontology."order"'
        return await _ask(server, "POST", "/data/sql", role, {"sql": sql})
    if language == "cypher":
        resp = await _ask(server, "GET", "/data/graph-schema", "org_admin")
        assert resp.status_code == 200, resp.text
        (label,) = [n for n in resp.json()["node_labels"] if n["label"] == "Ontology:Order"]
        (source,) = [p for p in label["properties"] if _names_source_table(p)]
        cypher = f"MATCH (n:Ontology:Order) RETURN n.{source} AS s"
        return await _ask(server, "POST", "/data/cypher", role, {"query": cypher, "variables": {}})
    if language == "graphql":
        field = await _graphql_field(server, "order")
        query = f"{{ {field} {{ s: sourceTable }} }}"
        return await _ask(server, "POST", "/data/graphql", role, {"query": query})
    resp = await _ask(server, "GET", "/data/sparql/vocabulary", "org_admin")
    assert resp.status_code == 200, resp.text
    vocabulary = resp.json()
    order = f"{vocabulary['prefixes']['ontology']}order#"
    (source,) = [
        p["iri"]
        for p in vocabulary["predicates"]
        if p["iri"].startswith(order) and _names_source_table(p["property"])
    ]
    async with httpx.AsyncClient(base_url=server.base_url, timeout=120.0) as client:
        return await client.post(
            "/data/sparql",
            content=f"SELECT ?s WHERE {{ ?n <{source}> ?s }}",
            headers={
                "Content-Type": "application/sparql-query",
                "Accept": "application/sparql-results+json",
                "X-Provisa-Role": role,
            },
        )


def _tables_read(language: str, body: dict[str, Any]) -> list[str]:
    if language == "sparql":
        return [b["s"]["value"] for b in body["results"]["bindings"]]
    if language == "graphql":
        assert "errors" not in body, body
        (rows,) = body["data"].values()
    else:
        rows = body["data"]["sql"] if language == "sql" else body["rows"]
    return [r["s"] for r in rows]


_LANGUAGES = ["sql", "cypher", "graphql", "sparql"]


@pytest.mark.parametrize("language", _LANGUAGES)
@pytest.mark.parametrize("role", ["clerk", "teller"])
async def test_a_class_is_read_by_the_rights_on_its_tables_in_every_language(
    server, role, language
):
    """The teller, unlike the clerk, does not read the glossary: the Class answers both alike."""
    resp = await _read_class(server, language, role)
    assert resp.status_code == 200, resp.text
    assert _tables_read(language, resp.json()) == ["shop.orders"] * 3


@pytest.mark.parametrize("language", _LANGUAGES)
async def test_a_role_served_none_of_a_classs_tables_reads_it_in_no_language(server, language):
    """Refused in SQL, Cypher and GraphQL. SPARQL answers a predicate the role's vocabulary does not
    hold as RDF does, with no solution: such a Class gives none of its instances (REQ-2163)."""
    resp = await _read_class(server, language, "by_id_only")
    if language == "sparql":
        assert resp.status_code == 200, resp.text
        assert _tables_read(language, resp.json()) == []
        return
    assert resp.status_code != 200 or resp.json().get("errors"), resp.text
    assert "shop.orders" not in resp.text


async def test_the_graph_pages_counts_hold_the_class_for_a_reader_of_its_tables(server):
    resp = await _ask(server, "GET", "/data/graph-counts", "teller")
    assert resp.status_code == 200, resp.text
    assert resp.json()["label_counts"]["Ontology:Order"] == {"count": 3}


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
