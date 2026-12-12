# Copyright (c) 2026 Kenneth Stott
# Canary: 03de2839-bbc6-452b-9c5a-592d40eb6268
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Issue #104: /data/query dispatches to the three language endpoints by calling them as plain
functions, so FastAPI resolves none of their parameters. Every header and query parameter the
callee declares must be passed explicitly — an unpassed ``Header(None)`` arrives as the marker
object, which is not a string (the 500 in _parse_accept) and, for ``Query(None)``, is truthy (the
unconditional 410 on the Cypher path).
"""

from __future__ import annotations

import inspect
from types import SimpleNamespace

import pytest
from fastapi import FastAPI, Header, Query
from fastapi.testclient import TestClient

from provisa.api.data.endpoint import graphql_endpoint
from provisa.api.data.endpoint_dev import QueryRequest, unified_query_endpoint
from provisa.api.data.endpoint_dev import router, sql_endpoint
from provisa.api.rest.cypher_router import cypher_query


def _fastapi_params(fn) -> set[str]:
    """The header and query parameters the caller must supply: those whose default is a FastAPI
    marker, and the keyword-only ones with no default (``graphql_endpoint`` reads its headers from
    the raw request on its routes and takes them as keywords, REQ-2403)."""
    return {
        name
        for name, p in inspect.signature(fn).parameters.items()
        if isinstance(p.default, type(Header(None)))
        or isinstance(p.default, type(Query(None)))
        or (p.kind is p.KEYWORD_ONLY and p.default is p.empty)
    }


@pytest.mark.parametrize("target", ["sql", "graphql", "cypher"])
@pytest.mark.asyncio
async def test_every_marker_parameter_of_the_callee_is_passed(monkeypatch, target):
    queries = {
        "sql": "SELECT 1",
        "graphql": "{ pets { id } }",
        "cypher": "MATCH (n) RETURN n",
    }
    callees = {
        "sql": (sql_endpoint, "provisa.api.data.endpoint_dev", "sql_endpoint"),
        "graphql": (graphql_endpoint, "provisa.api.data.endpoint", "graphql_endpoint"),
        "cypher": (cypher_query, "provisa.api.rest.cypher_router", "cypher_query"),
    }
    real, module, attr = callees[target]
    required = _fastapi_params(real)
    assert required, f"{attr} declares no FastAPI parameters — the check would be vacuous"
    seen: dict = {}

    async def _spy(*args, **kwargs):
        seen.update(kwargs)
        return {"ok": True}

    monkeypatch.setattr(f"{module}.{attr}", _spy)
    monkeypatch.setattr("provisa.api.data.endpoint_dev._resolve_role_id", lambda *a: "org_admin")

    raw_request = SimpleNamespace(state=SimpleNamespace(), headers={})
    body = QueryRequest(query=queries[target])
    result = await unified_query_endpoint(
        raw_request,
        body,
        x_provisa_role="org_admin",
        accept="application/json",
        x_provisa_stats=None,
        x_provisa_trace=None,
    )

    assert result == {"ok": True}
    missing = required - set(seen)
    assert not missing, f"{attr} would receive FastAPI marker defaults for: {sorted(missing)}"
    for name, value in seen.items():
        assert not isinstance(value, (type(Header(None)), type(Query(None)))), name


@pytest.fixture
def graphql_over_query(monkeypatch):
    """POSTs a GraphQL query to /data/query with the given headers; returns the response and the
    keyword arguments of each call that reached ``graphql_endpoint``."""
    calls: list[dict] = []

    async def _spy(_raw_request, _request, **kwargs):
        calls.append(kwargs)
        return {"data": {}}

    monkeypatch.setattr("provisa.api.data.endpoint.graphql_endpoint", _spy)
    monkeypatch.setattr("provisa.api.data.endpoint_dev._resolve_role_id", lambda *a: "org_admin")
    app = FastAPI()
    app.include_router(router)
    client = TestClient(app)

    def _post(headers: dict[str, str]):
        return client.post("/data/query", json={"query": "{ pets { id } }"}, headers=headers), calls

    return _post


@pytest.mark.parametrize(
    ("header", "sent", "param", "read"),
    [
        ("X-Provisa-Redirect", "true", "x_provisa_redirect", "true"),
        ("X-Provisa-Redirect-Format", "parquet", "x_provisa_redirect_format", "parquet"),
        ("X-Provisa-Redirect-Threshold", "0", "x_provisa_redirect_threshold", 0),
    ],
)
def test_a_redirect_header_reaches_graphql(graphql_over_query, header, sent, param, read):
    """REQ-137: each redirect header sent with GraphQL on /data/query is the one /data/graphql
    would read; the two not sent stay absent."""
    response, calls = graphql_over_query({header: sent})
    assert response.status_code == 200, response.text
    (kwargs,) = calls
    asked = {name: value for name, value in kwargs.items() if name.startswith("x_provisa_redirect")}
    assert asked == {
        "x_provisa_redirect": None,
        "x_provisa_redirect_format": None,
        "x_provisa_redirect_threshold": None,
        param: read,
    }


def test_an_unreadable_threshold_is_refused_for_graphql(graphql_over_query):
    response, calls = graphql_over_query({"X-Provisa-Redirect-Threshold": "many"})
    assert response.status_code == 400, response.text
    assert calls == []
