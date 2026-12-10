# Copyright (c) 2026 Kenneth Stott
# Canary: cd0b40a7-3434-4988-8970-1f0f55344a76
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Integration: a branded remote GraphQL source records its built-in code at save, from the brand's
shipped schema, with its token held as a vault reference, so the first table registered on it
writes nothing to the model after its build reads the ``model`` stamp (REQ-2267, amended
2026-12-09, CODE AT SAVE WITH ITS CREDENTIAL; REQ-1914).

GitHub and Shopify refuse an anonymous caller: the remote here answers 401 to any request without
the token, so a save that introspected the endpoint without it would be refused.

integration: mock-justified -- respx intercepts outbound HTTP to api.github.com and a store's
myshopify.com address, third-party services outside the compose stack. The app, its control
plane, the secrets vault and the model store are real."""

# Requirements: REQ-2267, REQ-1923, REQ-1914

from __future__ import annotations

import json
import os
import uuid

import httpx
import pytest
import pytest_asyncio
import respx
from httpx import ASGITransport, AsyncClient

pytestmark = [pytest.mark.integration, pytest.mark.asyncio(loop_scope="session")]

_RUN = uuid.uuid4().hex[:8]
_GITHUB_SOURCE = f"it-gh-code-{_RUN}"
_SHOPIFY_SOURCE = f"it-shop-code-{_RUN}"
_DOMAIN = f"it_gh_code_{_RUN}"
_TOKEN = f"ghp_code_at_save_{_RUN}"

GITHUB_URL = "https://api.github.com/graphql"
SHOPIFY_URL = "https://it-shop.myshopify.com/admin/api/2026-10/graphql.json"


@pytest_asyncio.fixture(scope="module", loop_scope="session")
async def client():
    os.environ.setdefault("PG_PASSWORD", "provisa")

    from provisa.api.app import create_app

    app = create_app()

    async with app.router.lifespan_context(app):
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as c:
            yield c
            from tests.helpers import retire_tables_of_source

            for sid in (_GITHUB_SOURCE, _SHOPIFY_SOURCE):
                await retire_tables_of_source(c, sid)


def _the_rest_goes_out() -> None:
    """Only the brands' endpoints are mocked; any other host the deployment reaches is called as
    it would be. Added after the test's own routes, so it matches only what they do not."""
    respx.route().pass_through()


def _gated(header: str, sent: str, answer: dict):
    """A remote that refuses every caller without the token (401) and is never asked for its
    schema: ``asked`` records every query it was sent."""
    asked: list[str] = []

    def respond(request: httpx.Request) -> httpx.Response:
        query = json.loads(request.content)["query"]
        asked.append(query)
        if request.headers.get(header) != sent:
            return httpx.Response(401, json={"message": "Bad credentials"})
        if "__schema" in query:
            return httpx.Response(500, json={"message": "introspection is not expected"})
        return httpx.Response(200, json={"data": answer})

    return respond, asked


def _github_answer() -> dict:
    page = {
        "nodes": [{"title": "First issue", "number": 1}],
        "pageInfo": {"hasNextPage": False, "endCursor": None},
    }
    return {"viewer": {"login": "octocat", "issues": page}}


async def _gql(client, query: str) -> dict:
    resp = await client.post("/admin/graphql", json={"query": query})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert "errors" not in body, body
    return body["data"]


async def _stored_row(source_id: str) -> dict:
    from sqlalchemy import select

    from provisa.api.app import state
    from provisa.core.schema_org import sources

    async with state.model_db.acquire() as conn:
        row = (await conn.execute_core(select(sources).where(sources.c.id == source_id))).fetchone()
    assert row is not None
    return dict(row._mapping)


async def _model_stamp(client) -> dict:
    resp = await client.get("/health")
    assert resp.status_code == 200, resp.text
    return resp.json()["config"]["model"]


@respx.mock
async def test_a_github_save_records_its_code_and_its_first_table_leaves_the_stamp(client):
    respond, asked = _gated("authorization", f"Bearer {_TOKEN}", _github_answer())
    respx.post(GITHUB_URL).mock(side_effect=respond)
    _the_rest_goes_out()

    resp = await client.post(
        "/admin/sources/graphql-remote",
        json={
            "source_id": _GITHUB_SOURCE,
            "brand": "github",
            "cache_ttl": 300,
            "auth": {"type": "bearer", "token": _TOKEN},
        },
    )
    assert resp.status_code == 200, resp.text

    row = await _stored_row(_GITHUB_SOURCE)
    reference = row["password_ref"]
    assert reference.startswith("${secret:"), "the source holds a vault reference"
    assert row["mapping"]["code"] == {"kind": "builtin"}
    assert row["mapping"]["secrets"] == {"credential": reference}
    assert _TOKEN not in json.dumps(row, default=str)
    assert not any("__schema" in q for q in asked), "a brand's schema is shipped, never asked"

    await _gql(
        client,
        f'mutation {{ createDomain(input: {{ id: "{_DOMAIN}", description: "" }}) {{ success }} }}',
    )
    registered = (
        await _gql(
            client,
            f'mutation {{ registerTable(input: {{ sourceId: "{_GITHUB_SOURCE}", '
            f'domainId: "{_DOMAIN}", schemaName: "graphql", '
            # A plain list: the code serves it as a table (a read with required arguments is
            # an operation on such a table, registered after it).
            'tableName: "gh__viewer_issues", columns: [] }) '
            "{ success message code } }",
        )
    )["registerTable"]
    assert registered["success"], registered
    # The registration's build wrote nothing to the model: the runtime is loaded at the stamp the
    # control plane holds, and the source's row is as the save stored it.
    stamp = await _model_stamp(client)
    assert stamp["loaded"] == stamp["stored"], stamp
    assert (await _stored_row(_GITHUB_SOURCE))["mapping"] == row["mapping"]


@respx.mock
async def test_a_shopify_save_records_its_code_with_its_token_as_a_vault_reference(client):
    respond, asked = _gated("x-shopify-access-token", _TOKEN, {"shop": {"name": "IT Shop"}})
    respx.post(SHOPIFY_URL).mock(side_effect=respond)
    _the_rest_goes_out()

    resp = await client.post(
        "/admin/sources/graphql-remote",
        json={
            "source_id": _SHOPIFY_SOURCE,
            "brand": "shopify",
            "setup": {"store": "it-shop"},
            "cache_ttl": 300,
            "auth": {"type": "bearer", "token": _TOKEN},
        },
    )
    assert resp.status_code == 200, resp.text
    row = await _stored_row(_SHOPIFY_SOURCE)
    reference = row["password_ref"]
    assert reference.startswith("${secret:")
    assert row["mapping"]["code"] == {"kind": "builtin"}
    assert row["mapping"]["secrets"] == {"credential": reference}
    assert row["mapping"]["auth"]["header"] == "X-Shopify-Access-Token"
    assert _TOKEN not in json.dumps(row, default=str)
    assert not any("__schema" in q for q in asked)
