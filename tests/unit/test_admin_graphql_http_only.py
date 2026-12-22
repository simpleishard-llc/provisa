# Copyright (c) 2026 Kenneth Stott
# Canary: 6ebc46ac-ddd0-45d3-becd-4912a6976caf
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The admin GraphQL API answers HTTP alone (REQ-1958).

The auth middleware resolves an identity for HTTP requests only; a WebSocket passes through it
unresolved. The admin schema has no subscriptions, so its router offers no WebSocket protocol: a
connection is closed before any query runs, and no admin resolver is ever reached without the
identity its catalog and rights are read from.

GraphQL over WebSocket on the data API (REQ-2397) keeps the same property: the socket is a transport
only, and each ``subscribe`` is answered by sending ``POST /data/graphql`` through the application,
auth middleware included, so its resolver runs as the identity that POST resolves or not at all."""

from __future__ import annotations

import base64

import pytest
from starlette.testclient import TestClient
from starlette.websockets import WebSocketDisconnect
from tests.timed_answers import untimed


def test_a_websocket_to_the_admin_graphql_api_runs_no_query(monkeypatch):
    monkeypatch.setenv("PROVISA_CONFIG", "config/provisa.yaml")
    from provisa.api.admin import schema_query
    from provisa.api.app import create_app

    reached: list[str] = []

    async def _tables(self, info):
        reached.append("tables")
        return []

    monkeypatch.setattr(schema_query.Query, "tables", _tables)
    client = TestClient(create_app())
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect(
            "/admin/graphql", subprotocols=["graphql-transport-ws"]
        ) as ws:
            ws.send_json({"type": "connection_init"})
            ws.send_json(
                {"type": "subscribe", "id": "1", "payload": {"query": "{ tables { id } }"}}
            )
            ws.receive_json()
    assert reached == []


def _websocket_paths(app) -> list[str]:
    """Every WebSocket route the app serves."""
    from starlette.routing import Mount, WebSocketRoute

    found: list[str] = []

    def walk(routes, prefix: str) -> None:
        for route in routes:
            path = prefix + getattr(route, "path", "")
            if isinstance(route, WebSocketRoute) or type(route).__name__ == "APIWebSocketRoute":
                found.append(path)
            if isinstance(route, Mount):
                walk(route.routes or [], path)

    walk(app.router.routes, "")
    return found


_SUPERUSER = {"username": "su-ws", "password": "pw-ws"}
_SIGNED_IN = "Basic " + base64.b64encode(b"su-ws:pw-ws").decode()


class _RefusesEveryToken:
    """A provider that accepts no credential of its own: the superuser is the one identity the
    middleware resolves here."""

    auth_scheme = "bearer"

    async def validate_token(self, token: str):
        raise ValueError("no token is accepted")


def _secured_auth_settings() -> dict:
    """The AuthMiddleware settings of a secured deployment, resolved without a control plane."""
    return {
        "provider": _RefusesEveryToken(),
        "mapping_rules": [],
        "default_role": "analyst",
        "db_pool": None,
        "admin_pool": None,
        "assignments_source": "claims",
        "default_assignments": [],
        "multitenancy": False,
        "default_org_id": "root",
        "superuser": dict(_SUPERUSER),
        "superuser_session_secret": None,
        "bootstrap_superadmin": False,
    }


def _serve_without_a_control_plane(monkeypatch) -> None:
    """An identified request is bound to its org's prod environment and runtime, which live in
    the control plane this unit test has none of: each step answers as it does for an org_admin
    of a running single-org deployment. Identity is not among them -- it is the auth middleware's
    own, resolved above these."""
    from provisa.api import app as app_module
    from provisa.api import env_routing
    from provisa.auth import middleware

    async def _capabilities(identity, org_id, claims=None):
        return set()

    async def _prod(admin_db, org_id, identity, requested_env, env_caps):
        assert requested_env is None
        return env_routing.PROD

    async def _no_owner(admin_db, org_id, env, identity):
        return None

    async def _serving(org_id, env):
        assert (org_id, env) == ("root", env_routing.PROD)

    monkeypatch.setattr(middleware, "org_env_capabilities", _capabilities)
    monkeypatch.setattr(env_routing, "resolve_selected_env", _prod)
    monkeypatch.setattr(env_routing, "bind_owner_capabilities", _no_owner)
    monkeypatch.setattr(app_module, "ensure_serving_runtime", _serving)


def _secured_app(monkeypatch, resolved: list[str]):
    """The app with auth secured and ``POST /data/graphql`` answered by a resolver that records
    the identity the auth middleware resolved for its request."""
    monkeypatch.setenv("PROVISA_CONFIG", "config/provisa.yaml")
    from fastapi.routing import APIRoute
    from starlette.requests import Request
    from starlette.responses import JSONResponse

    from provisa.api.admin import schema_query
    from provisa.api.app import create_app
    from provisa.auth import wiring

    async def _tables(self, info):
        resolved.append("admin:tables")
        return []

    monkeypatch.setattr(schema_query.Query, "tables", _tables)
    monkeypatch.setattr(wiring, "_resolve_auth_settings", _secured_auth_settings)
    _serve_without_a_control_plane(monkeypatch)
    app = create_app()

    async def _resolver(scope, receive, send):
        identity = Request(scope, receive).state.identity
        resolved.append(identity.user_id)
        await JSONResponse({"data": {"whoami": identity.user_id}})(scope, receive, send)

    (post,) = [
        r
        for r in app.router.routes
        if isinstance(r, APIRoute) and r.path == "/data/graphql" and "POST" in r.methods
    ]
    monkeypatch.setattr(post, "app", _resolver)
    return app


def test_the_app_serves_websockets_at_the_admin_and_data_graphql_paths_only(monkeypatch):
    """Each WebSocket route is held to REQ-1958 below: a new one is a test to write first."""
    monkeypatch.setenv("PROVISA_CONFIG", "config/provisa.yaml")
    from provisa.api.app import create_app

    assert sorted(_websocket_paths(create_app())) == ["/admin/graphql", "/data/graphql"]


@pytest.mark.parametrize(
    "headers",
    [{}, {"authorization": _SIGNED_IN, "x-provisa-role": "org_admin"}],
    ids=["unauthenticated", "with-credentials"],
)
def test_no_admin_graphql_websocket_runs_a_query(monkeypatch, headers):
    """The admin router offers no WebSocket protocol, with credentials or without."""
    resolved: list[str] = []
    client = TestClient(_secured_app(monkeypatch, resolved))
    for protocol in ("graphql-transport-ws", "graphql-ws"):
        with pytest.raises(WebSocketDisconnect):
            with client.websocket_connect(
                "/admin/graphql", subprotocols=[protocol], headers=headers
            ) as ws:
                ws.send_json({"type": "connection_init"})
                ws.receive_json()
    assert resolved == []


def _subscribe(client: TestClient, init: dict | None, handshake: dict) -> dict:
    with client.websocket_connect(
        "/data/graphql", subprotocols=["graphql-transport-ws"], headers=handshake
    ) as ws:
        ws.send_json({"type": "connection_init", **({"payload": init} if init else {})})
        assert ws.receive_json() == {"type": "connection_ack"}
        ws.send_json(
            {"type": "subscribe", "id": "1", "payload": {"query": "subscription { whoami }"}}
        )
        return ws.receive_json()


@pytest.mark.parametrize(
    "handshake",
    [{}, {"authorization": "Bearer not-accepted"}],
    ids=["no-credential", "refused-credential"],
)
def test_a_data_graphql_subscribe_without_an_identity_reaches_no_resolver(monkeypatch, handshake):
    """Each subscribe on /data/graphql is its POST through the auth middleware: without an
    identity it resolves for HTTP, the operation is refused and no resolver runs."""
    resolved: list[str] = []
    client = TestClient(_secured_app(monkeypatch, resolved))
    answer = _subscribe(client, None, handshake)
    assert answer["type"] == "error"
    assert answer["id"] == "1"
    assert resolved == []


@pytest.mark.parametrize(
    "handshake, init",
    [
        ({"authorization": _SIGNED_IN}, None),
        ({}, {"Authorization": _SIGNED_IN}),
        ({"authorization": "Bearer not-accepted"}, {"headers": {"Authorization": _SIGNED_IN}}),
    ],
    ids=["handshake-header", "connection-params", "init-headers-over-handshake"],
)
def test_a_data_graphql_subscribe_is_resolved_with_the_identity_http_resolves(
    monkeypatch, handshake, init
):
    """A signed-in subscribe reaches the resolver as the identity the auth middleware resolved
    for its request -- the same one the POST with those headers gets."""
    resolved: list[str] = []
    client = TestClient(_secured_app(monkeypatch, resolved))
    assert _subscribe(client, init, handshake) == {
        "id": "1",
        "type": "next",
        "payload": {"data": {"whoami": "su-ws"}},
    }
    over_http = client.post(
        "/data/graphql",
        json={"query": "subscription { whoami }"},
        headers={"authorization": _SIGNED_IN},
    )
    assert untimed(over_http.json()) == {"data": {"whoami": "su-ws"}}
    assert resolved == ["su-ws", "su-ws"]
