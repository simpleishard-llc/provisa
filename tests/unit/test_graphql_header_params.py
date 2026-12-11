# Copyright (c) 2026 Kenneth Stott
# Canary: 5a1de7fd-f882-4308-9cee-49f7c9a6676e
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""/data/graphql reads its eight request headers from the raw request (REQ-2403, small-query fix 8).

FastAPI's dependency solving for eight ``Header()`` parameters and the body dependency cost about
0.15 ms a request. The routes take only the raw request, still list the headers in OpenAPI, and
refuse an unreadable ``X-Provisa-Redirect-Threshold`` with the ApiError every other HTTP data
surface raises for it.
"""

# Requirements: REQ-2403, REQ-029, REQ-2167

from __future__ import annotations

import asyncio
import time
from contextlib import AsyncExitStack
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.dependencies.utils import solve_dependencies
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from starlette.requests import Request

from provisa.api.data import endpoint

_HEADERS = {
    "x-provisa-role": "analyst",
    "accept": "application/json",
    "x-provisa-redirect": "true",
    "x-provisa-redirect-threshold": "25",
    "x-provisa-redirect-format": "parquet",
    "x-provisa-stats": "true",
    "x-provisa-normalized": "true",
    "x-provisa-trace": "debug",
}
_EXPECTED_KWARGS = {
    "x_provisa_role": "analyst",
    "accept": "application/json",
    "x_provisa_redirect": "true",
    "x_provisa_redirect_threshold": 25,
    "x_provisa_redirect_format": "parquet",
    "x_provisa_stats": "true",
    "x_provisa_normalized": "true",
    "x_provisa_trace": "debug",
}


def _route(method: str) -> APIRoute:
    for route in endpoint.router.routes:
        if (
            isinstance(route, APIRoute)
            and route.path == "/data/graphql"
            and method in route.methods
        ):
            return route
    raise AssertionError(f"no {method} /data/graphql route")


@pytest.fixture
def captured(monkeypatch) -> tuple[TestClient, list[tuple[Any, dict]]]:
    calls: list[tuple[Any, dict]] = []

    async def _answer(raw_request, request, **kwargs):
        calls.append((request, kwargs))
        return {"data": {}}

    monkeypatch.setattr(endpoint, "graphql_endpoint", _answer)
    app = FastAPI()
    app.include_router(endpoint.router)
    return TestClient(app), calls


@pytest.mark.parametrize("method", ["POST", "GET"])
def test_the_route_solves_no_header_or_body_dependency(method):
    dependant = _route(method).dependant
    assert dependant.header_params == []
    assert dependant.dependencies == []
    assert dependant.body_params == []


@pytest.mark.parametrize("method", ["post", "get"])
def test_openapi_still_lists_the_eight_headers(method):
    app = FastAPI()
    app.include_router(endpoint.router)
    operation = app.openapi()["paths"]["/data/graphql"][method]
    headers = {p["name"] for p in operation["parameters"] if p["in"] == "header"}
    assert headers == set(_HEADERS)
    threshold = next(
        p for p in operation["parameters"] if p["name"] == "x-provisa-redirect-threshold"
    )
    assert threshold["schema"]["type"] == "integer"


def test_post_hands_the_headers_and_body_to_the_endpoint(captured):
    client, calls = captured
    response = client.post(
        "/data/graphql", json={"query": "{ trips { id } }", "variables": {"a": 1}}, headers=_HEADERS
    )
    assert response.status_code == 200, response.text
    ((request, kwargs),) = calls
    assert request.query == "{ trips { id } }"
    assert request.variables == {"a": 1}
    assert kwargs == _EXPECTED_KWARGS


def test_get_hands_the_headers_and_url_parameters_to_the_endpoint(captured):
    client, calls = captured
    response = client.get("/data/graphql", params={"query": "{ trips { id } }"}, headers=_HEADERS)
    assert response.status_code == 200, response.text
    ((request, kwargs),) = calls
    assert request.query == "{ trips { id } }"
    assert kwargs == _EXPECTED_KWARGS


def test_absent_headers_reach_the_endpoint_as_none(captured):
    client, calls = captured
    response = client.post("/data/graphql", json={"query": "{ trips { id } }"})
    assert response.status_code == 200, response.text
    ((_, kwargs),) = calls
    assert kwargs["x_provisa_redirect_threshold"] is None
    assert kwargs["x_provisa_role"] is None
    assert kwargs["x_provisa_trace"] is None


@pytest.mark.parametrize("method", ["post", "get"])
@pytest.mark.parametrize("threshold", ["many", "", "-5", "1.5"])
def test_an_unreadable_threshold_is_refused_by_name(captured, method, threshold):
    client, calls = captured
    kwargs: dict[str, Any] = {"headers": {"x-provisa-redirect-threshold": threshold}}
    if method == "post":
        kwargs["json"] = {"query": "{ trips { id } }"}
    else:
        kwargs["params"] = {"query": "{ trips { id } }"}
    response = getattr(client, method)("/data/graphql", **kwargs)
    assert response.status_code == 400, response.text
    assert (
        "X-Provisa-Redirect-Threshold must be a whole number of rows" in response.json()["detail"]
    )
    assert calls == []


def test_the_refusal_is_the_api_error_of_the_other_surfaces():
    from provisa.api.errors import ApiError

    with pytest.raises(ApiError) as caught:
        endpoint.graphql_header_parameters(_request({"x-provisa-redirect-threshold": "many"}))
    assert caught.value.code == "data.invalid_redirect_threshold"
    assert caught.value.params == {"threshold": "many"}


def _request(headers: dict[str, str], stack: AsyncExitStack | None = None) -> Request:
    scope: dict[str, Any] = {
        "type": "http",
        "method": "POST",
        "path": "/data/graphql",
        "query_string": b"",
        "headers": [(k.encode(), v.encode()) for k, v in headers.items()],
    }
    if stack is not None:  # the exit stacks FastAPI's request handler puts in the scope
        scope["fastapi_inner_astack"] = stack
        scope["fastapi_function_astack"] = stack
    return Request(scope)


def test_parameter_resolution_per_request(monkeypatch):
    """Micro-benchmark: µs per request from the raw request to ``graphql_endpoint``'s arguments for
    POST /data/graphql -- FastAPI's dependency solving, then the route reading its body and headers.
    """
    route = _route("POST")
    body = b'{"query": "{ trips { id } }"}'
    handed: list[dict] = []

    async def _answer(raw_request, request, **kwargs):
        handed.append(kwargs)
        return None

    monkeypatch.setattr(endpoint, "graphql_endpoint", _answer)

    async def _resolve_many(n: int) -> float:
        async with AsyncExitStack() as stack:
            start = time.perf_counter()
            for _ in range(n):
                request = _request(_HEADERS, stack)
                request._body = body  # the body read once, as the ASGI receive would hand it
                solved = await solve_dependencies(
                    request=request,
                    dependant=route.dependant,
                    async_exit_stack=stack,
                    embed_body_fields=False,
                )
                assert not solved.errors, solved.errors
                await route.dependant.call(**solved.values)
            return (time.perf_counter() - start) / n * 1e6

    asyncio.run(_resolve_many(200))
    per_request = asyncio.run(_resolve_many(2000))
    assert handed[-1] == _EXPECTED_KWARGS
    print(f"\n/data/graphql parameter resolution: {per_request:.1f} us per request")
