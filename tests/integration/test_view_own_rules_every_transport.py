# Copyright (c) 2026 Kenneth Stott
# Canary: 8c2e4f61-0d7a-4b93-a5c8-f19b36d2e704
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Every protocol reads a materialized view by the view's own rules (REQ-1922).

One real server and one table of two orders, whose region is masked for ``reader`` and whose rows
are filtered for it to one. The view over it starts with the mask, copied to its own column, and
without the row filter, which stays the table's: so ``reader`` gets every row of the view on every
protocol, each with its region masked, and ``org_admin`` the regions as they are."""

# Requirements: REQ-1922

from __future__ import annotations

import asyncio
import json
import os
import time
import urllib.parse
import urllib.request

import pytest

from tests.integration.test_row_filter_every_transport import _http, _ok
from tests.integration.worker_boot_harness import WorkerBoot, _config

pytestmark = [pytest.mark.integration]

_PG_HOST = os.environ.get("PG_HOST", "localhost")
_PG_PORT = int(os.environ.get("PG_PORT", "5432"))
_AS_STORED = {(1, "east"), (2, "west")}
_MASKED = {(1, "GONE"), (2, "GONE")}
_SQL = "SELECT id, region FROM sales.view_order_copy"
_CYPHER = "MATCH (n:ViewOrderCopy) RETURN n.id AS id, n.region AS region"


def _pairs(rows) -> set[tuple[int, str]]:
    return {(int(r["id"]), r["region"]) for r in rows}


def _sql_http(boot, role: str) -> set[tuple[int, str]]:
    return _pairs(_ok(*_http(boot, role, "POST", "/data/sql", {"sql": _SQL}))["data"]["sql"])


def _graphql(boot, role: str) -> set[tuple[int, str]]:
    query = {"query": "{ s__viewOrderCopy { id region } }"}
    out = _ok(*_http(boot, role, "POST", "/data/graphql", query))
    return _pairs(out["data"]["s__viewOrderCopy"])


def _rest(boot, role: str) -> set[tuple[int, str]]:
    return _pairs(_ok(*_http(boot, role, "GET", "/data/rest/sales/view_order_copy"))["data"])


def _jsonapi(boot, role: str) -> set[tuple[int, str]]:
    out = _ok(*_http(boot, role, "GET", "/data/jsonapi/sales/view_order_copy"))
    return {(int(r["id"]), r["attributes"]["region"]) for r in out["data"]}


def _cypher(boot, role: str) -> set[tuple[int, str]]:
    return _pairs(_ok(*_http(boot, role, "POST", "/data/cypher", {"query": _CYPHER}))["rows"])


def _bolt(boot, role: str) -> set[tuple[int, str]]:
    from neo4j import GraphDatabase

    driver = GraphDatabase.driver(f"bolt://127.0.0.1:{boot.ports['bolt']}", auth=(role, ""))
    try:
        with driver.session() as session:
            return _pairs(session.run(_CYPHER))
    finally:
        driver.close()


def _pgwire(boot, role: str) -> set[tuple[int, str]]:
    import psycopg

    with psycopg.connect(
        host="127.0.0.1",
        port=boot.ports["pgwire"],
        user=role,
        password="provisa",
        dbname="provisa",
        autocommit=True,
        connect_timeout=30,
    ) as conn:
        return {(r[0], r[1]) for r in conn.execute(_SQL).fetchall()}


def _flight(boot, role: str) -> set[tuple[int, str]]:
    import pyarrow.flight as fl

    client = fl.connect(f"grpc://127.0.0.1:{boot.ports['flight']}")
    try:
        ticket = fl.Ticket(json.dumps({"query": _SQL, "role": role}).encode())
        return _pairs(client.do_get(ticket).read_all().to_pylist())
    finally:
        client.close()


def _grpc(boot, role: str) -> set[tuple[int, str]]:
    import grpc
    from google.protobuf.message_factory import GetMessageClass

    from tests.grpc_proto_client import role_descriptor_pool

    _pool, svc = role_descriptor_pool(f"http://127.0.0.1:{boot.ports['http']}", role)
    method = next(
        m
        for m in svc.methods
        if m.name.startswith("Query")
        and "ordercopy" in m.name.lower().replace("_", "")
        and not m.name.endswith(("Aggregate", "GroupBy", "Batch"))
    )
    request = GetMessageClass(method.input_type)
    channel = grpc.insecure_channel(f"127.0.0.1:{boot.ports['grpc']}")
    try:
        rpc = channel.unary_stream(
            f"/{svc.full_name}/{method.name}",
            request_serializer=request.SerializeToString,
            response_deserializer=GetMessageClass(method.output_type).FromString,
        )
        answered = rpc(request(), metadata=(("x-provisa-role", role),), timeout=120)
        return {(m.id, m.region) for m in answered}
    finally:
        channel.close()


def _sparql(boot, role: str) -> set[tuple[int, str]]:
    predicates = _ok(*_http(boot, role, "GET", "/data/sparql/vocabulary"))["predicates"]
    named = {
        c: next(p["iri"] for p in predicates if p["iri"].endswith(f"order_copy#{c}"))
        for c in ("id", "region")
    }
    table = named["id"].rpartition("#")[0]
    query = (
        f"SELECT ?id ?region WHERE {{ ?o a <{table}> . "
        f"?o <{named['id']}> ?id . ?o <{named['region']}> ?region }}"
    )
    request = urllib.request.Request(
        f"http://127.0.0.1:{boot.ports['http']}/data/sparql",
        data=urllib.parse.urlencode({"query": query}).encode(),
        headers={
            "Content-Type": "application/x-www-form-urlencoded",
            "Accept": "application/sparql-results+json, application/json",
            "x-provisa-role": role,
        },
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=120) as resp:
        bindings = json.loads(resp.read())["results"]["bindings"]
    return {(int(b["id"]["value"]), b["region"]["value"]) for b in bindings}


def _mcp(boot, role: str) -> set[tuple[int, str]]:
    from mcp import ClientSession
    from mcp.client.streamable_http import streamablehttp_client

    async def call() -> str:
        url = f"http://127.0.0.1:{boot.ports['mcp']}/mcp"
        async with streamablehttp_client(url) as (read, write, _):
            async with ClientSession(read, write) as session:
                await session.initialize()
                result = await session.call_tool(
                    "run_sql", {"sql": _SQL, "role": role, "limit": 50}
                )
                assert not result.isError, result.content
                return "".join(getattr(c, "text", "") for c in result.content)

    return _pairs(_rows_in(json.loads(asyncio.run(call()))))


def _rows_in(answer) -> list[dict]:
    """The rows of an MCP answer: its list of objects that hold the two columns."""
    if isinstance(answer, list) and answer and isinstance(answer[0], dict) and "id" in answer[0]:
        return answer
    inside = answer.values() if isinstance(answer, dict) else ()
    return next((rows for part in inside if (rows := _rows_in(part))), [])


_READERS = {
    "sql_http": _sql_http,
    "graphql": _graphql,
    "rest": _rest,
    "jsonapi": _jsonapi,
    "cypher_http": _cypher,
    "bolt": _bolt,
    "pgwire": _pgwire,
    "flight": _flight,
    "grpc": _grpc,
    "sparql": _sparql,
    "mcp": _mcp,
}


@pytest.fixture(scope="module")
def server():
    base = _config(_PG_HOST, _PG_PORT, "unused")
    orders = base["tables"][0]
    readers = ["org_admin", "reader"]
    for column in orders["columns"]:
        column["visible_to"] = readers
        if column["name"] == "id":
            column["is_primary_key"] = True
        else:
            mask = {"type": "constant", "value": "GONE"}
            column["masks"] = [{"to": ["reader"], "mask": mask}, {"mask": None}]
    boot = WorkerBoot(
        1,
        pg_host=_PG_HOST,
        pg_port=_PG_PORT,
        extra_config={
            "tables": [orders],
            "roles": [
                {
                    "id": "reader",
                    "description": "Test role.",
                    "capabilities": ["query_development"],
                    "domain_access": ["*"],
                }
            ],
            "rls_rules": [
                {
                    "description": "Test rule.",
                    "table_id": "orders",
                    "role_id": "reader",
                    "filter": "region = 'east'",
                }
            ],
            "views": [
                {
                    "id": "order_copy",
                    "sql": "SELECT id, region FROM sales.orders",
                    "materialize": True,
                    "domain_id": "sales",
                    "columns": [
                        {
                            "name": "id",
                            "data_type": "integer",
                            "visible_to": readers,
                            "is_primary_key": True,
                        },
                        {"name": "region", "data_type": "varchar", "visible_to": readers},
                    ],
                }
            ],
        },
        # A SPARQL subject's IRI starts with the deployment's public address.
        env={"PROVISA_REDIRECT_ENABLED": "false", "PROVISA_PUBLIC_URL": "http://views.test"},
    )
    try:
        boot.create_database()
        boot.start()
        boot.wait_all_ready(timeout=300)
        _await_build(boot)
        yield boot
    finally:
        boot.cleanup()


def _await_build(boot) -> None:
    """The view is read from its stored rows alone: a read is refused until its first build."""
    deadline = time.monotonic() + 120
    while (answer := _http(boot, "org_admin", "POST", "/data/sql", {"sql": _SQL}))[0] == 503:
        assert time.monotonic() < deadline, answer
        time.sleep(0.5)
    assert answer[0] == 200, answer


@pytest.mark.parametrize("protocol", list(_READERS))
def test_a_view_is_read_by_its_own_rules(server, protocol):
    read = _READERS[protocol]
    assert read(server, "org_admin") == _AS_STORED
    assert read(server, "reader") == _MASKED
    assert read(server, "org_admin") == _AS_STORED


def test_the_table_it_is_built_from_keeps_its_row_filter(server):
    sql = {"sql": "SELECT id, region FROM sales.orders"}
    assert _pairs(_ok(*_http(server, "reader", "POST", "/data/sql", sql))["data"]["sql"]) == {
        (1, "GONE")
    }
