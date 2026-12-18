# Copyright (c) 2026 Kenneth Stott
# Canary: b14548d3-fd4f-4a45-b86c-fe747d509333
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Integration: a table named as a data product's member, in another domain (REQ-1634, REQ-433).

The standard demo's Pet Health product (domain pet-store) lists ``pets`` and its Workforce Ops
product (domain shelter) lists the seeded ``assignments``. Table names are per domain, so a steward
registers a table of either name in another domain through ``registerTable``; each product keeps the
member it has, in the store and in the configuration written from it.
"""

from __future__ import annotations

import os
import uuid

import pytest
import pytest_asyncio
import yaml
from httpx import ASGITransport, AsyncClient

pytestmark = [pytest.mark.integration, pytest.mark.asyncio(loop_scope="session")]


@pytest_asyncio.fixture(scope="module", loop_scope="session")
async def client():
    os.environ.setdefault("PG_PASSWORD", "provisa")

    from provisa.api.app import create_app

    app = create_app()

    async with app.router.lifespan_context(app):
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as c:
            yield c


async def _gql(client: AsyncClient, query: str) -> dict:
    resp = await client.post("/admin/graphql", json={"query": query})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert "errors" not in body, body["errors"]
    return body["data"]


async def _products(client: AsyncClient) -> dict[str, list[str]]:
    """Each product's tables, as the live configuration writes them."""
    resp = await client.get("/admin/config/live")
    assert resp.status_code == 200, resp.text
    return {p["id"]: p["tables"] for p in yaml.safe_load(resp.text)["data_products"]}


async def _member_ids(client: AsyncClient) -> dict[str, list[int]]:
    from provisa.api.app import state
    from provisa.core.repositories import data_product as data_product_repo

    assert state.model_db is not None
    async with state.model_db.acquire() as conn:
        return {
            product: await data_product_repo.member_table_ids(conn, product)
            for product in ("pet_health", "workforce_ops")
        }


@pytest_asyncio.fixture(loop_scope="session")
async def domain(client):
    """A domain of the test's own. REQ-2248: a deleted table is retired and keeps its domain, so
    the teardown retires what the test registered and leaves the domain."""
    name = f"req1634-{uuid.uuid4().hex[:8]}"
    created = await _gql(
        client,
        f'mutation {{ createDomain(input: {{ id: "{name}", description: "REQ-1634" }}) '
        "{ success message } }",
    )
    assert created["createDomain"]["success"], created
    yield name
    tables = await _gql(client, "{ tables { id domainId } }")
    for table in tables["tables"]:
        if table["domainId"] == name:
            deleted = await _gql(
                client, f"mutation {{ deleteTable(id: {table['id']}) {{ success message }} }}"
            )
            assert deleted["deleteTable"]["success"], deleted


async def test_a_members_name_is_registered_in_another_domain(client, domain):
    before = await _member_ids(client)
    assert await _products(client) == {
        "pet_health": ["pets", "vets"],
        "workforce_ops": ["assignments", "employees", "schedules"],
    }

    for name in ("pets", "assignments"):
        data = await _gql(
            client,
            f"""
            mutation {{
                registerTable(input: {{
                    sourceId: "__derived__", domainId: "{domain}", schemaName: "{domain}",
                    tableName: "{name}", viewSql: "SELECT 1 AS n",
                    columns: [{{ name: "n", visibleTo: ["public", "org_admin"] }}]
                }}) {{ success message code }}
            }}
            """,
        )
        assert data["registerTable"]["success"], data

    assert await _member_ids(client) == before
    # The written file leaves the seeded assignments out, so its bare name would read as the new
    # table's: it is named in full.
    written = await _products(client)
    assert written["pet_health"] == ["pets", "vets"]
    full = [name for name in written["workforce_ops"] if name.endswith(".assignments")]
    assert len(full) == 1 and full[0].startswith("graphql-demo."), written
    assert sorted(set(written["workforce_ops"]) - set(full)) == ["employees", "schedules"]
