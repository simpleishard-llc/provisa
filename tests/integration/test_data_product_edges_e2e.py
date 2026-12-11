# Copyright (c) 2026 Kenneth Stott
# Canary: 439fa7c3-7185-42bb-a382-2dd04c1caadf
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""E2E (REQ-2126, REQ-2156): a booted server's model build writes its lineage, and a data product's
lineage is read from the product lineage endpoint.

A data product's member view reads a governed Postgres table. The server starts from its
configuration (the control-plane DDL, the model build, the meta seed); the product's lineage, with
that table as its nearest input, is read from GET /data-products/{id}/lineage, on the DuckDB engine
with a control plane of its own and on the test stack's Trino.
"""

# Requirements: REQ-2126, REQ-2129, REQ-2156

from __future__ import annotations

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

pytest.importorskip("duckdb")

_CONFIG = "tests/fixtures/data_product_edges_config.yaml"
_ORG = "data_product_edges_e2e"
_SCHEMA = "dpe_e2e"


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


@pytest_asyncio.fixture(scope="module", params=["duckdb", "trino"])
async def server(request):
    from tests.integration.isolated_server import IsolatedServer, drop_org_schema

    conn = await _pg()
    try:
        await conn.execute(f"DROP SCHEMA IF EXISTS {_SCHEMA} CASCADE")
        await conn.execute(f"CREATE SCHEMA {_SCHEMA}")
        # REQ-2387: its source signs in as the source login, which this schema is opened to.
        for statement in source_login.grant_statements(_SCHEMA):
            await conn.execute(statement)
        await conn.execute(f"CREATE TABLE {_SCHEMA}.orders (id int PRIMARY KEY, customer text)")
    finally:
        await conn.close()
    org = f"{_ORG}_{request.param}"
    if request.param == "duckdb":
        srv = IsolatedServer(org, engine="duckdb", config=_CONFIG, control_plane="own")
    else:
        srv = IsolatedServer(org, engine="trino", config=_CONFIG)
    srv.start()
    try:
        yield srv
    finally:
        srv.stop_process()
        conn = await _pg()
        try:
            await conn.execute(f"DROP SCHEMA IF EXISTS {_SCHEMA} CASCADE")
        finally:
            await conn.close()
        if request.param == "trino":
            await drop_org_schema(org)


async def test_the_products_view_is_derived_from_the_table_it_reads(server):
    async with httpx.AsyncClient(base_url=server.base_url, timeout=120.0) as client:
        resp = await client.get(
            "/data-products/order_book/lineage", headers={"X-Provisa-Role": "org_admin"}
        )
    assert resp.status_code == 200, f"{resp.text}\n{server.dump_stderr_debug()[-6000:]}"
    body = resp.json()
    assert [(i["relation"], i["kind"]) for i in body["inputs"]] == [
        ("dpe.orders", "source_table")
    ], body["inputs"]
    sources = {e["source"] for e in body["edges"]}
    assert {"dpe.orders.id", "dpe.orders.customer"} <= sources, body["edges"]


async def test_the_product_edges_hold_no_lineage(server):
    """REQ-2156: a product's lineage is the endpoint's, cut to its reader; the meta view holds
    its relationships only."""
    async with httpx.AsyncClient(base_url=server.base_url, timeout=120.0) as client:
        resp = await client.post(
            "/data/sql",
            json={
                "sql": "SELECT kind FROM meta.data_product_edges WHERE product_id = 'order_book'",
                "role": "org_admin",
            },
        )
    assert resp.status_code == 200, f"{resp.text}\n{server.dump_stderr_debug()[-6000:]}"
    body = resp.json()
    rows = body.get("data") or body.get("rows") or []
    if isinstance(rows, dict):
        rows = next(iter(rows.values()))
    assert {r["kind"] for r in rows} <= {"relationship", "related"}, rows


async def test_the_views_columns_are_derived_from_the_tables_columns(server):
    """REQ-2129: the same build's column edges, in the product's lineage."""
    async with httpx.AsyncClient(base_url=server.base_url, timeout=120.0) as client:
        resp = await client.get(
            "/data-products/order_book/lineage", headers={"X-Provisa-Role": "org_admin"}
        )
    assert resp.status_code == 200, f"{resp.text}\n{server.dump_stderr_debug()[-6000:]}"
    edges = {(e["source"], e["target"]) for e in resp.json()["edges"]}
    assert ("dpe.orders.customer", "dpe.view_open_orders.customer") in edges, edges
