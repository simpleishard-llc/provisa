# Copyright (c) 2026 Kenneth Stott
# Canary: ca45e005-78f9-408e-8770-af5783ed2031
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""GraphQL over WebSocket, graphql-transport-ws (REQ-2397).

The socket is served beside ``POST /data/graphql``: each ``subscribe`` is that POST, answered by
the same handler, with the connection_init headers as its HTTP headers. Here the POST is a stand-in
that answers as the real one does -- an event stream for a subscription, JSON for a query, a 200
``errors`` body for a document that does not validate and a ``detail`` body for a refusal -- and
records the headers it was sent."""

# Requirements: REQ-2397

from __future__ import annotations

import json

import pytest
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, StreamingResponse
from starlette.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from provisa.api.data.subscription_ws import (
    GRAPHQL_TRANSPORT_WS,
    ProtocolError,
    connection_headers,
    sse_data_frames,
)
from provisa.api.data.subscription_ws import router as ws_router

_EVENTS = [{"data": {"orders": [{"id": 1}]}}, {"data": {"orders": [{"id": 1}, {"id": 3}]}}]


def _app(seen: list[dict]) -> FastAPI:
    app = FastAPI()

    @app.post("/data/graphql")
    async def graphql(request: Request):
        body = await request.json()
        seen.append({"headers": dict(request.headers), "body": body})
        query = body["query"]
        if request.headers.get("x-provisa-role") == "nobody":
            return JSONResponse(
                {"detail": "Role 'nobody' is not assigned", "code": "auth.role_not_assigned"},
                status_code=403,
            )
        if "refused" in query:
            # A subscribe refused before execution: a stream whose one frame carries errors.
            async def refusal():
                yield 'data: {"errors": [{"message": "Unknown subscription field: \'refused\'"}]}\n\n'

            return StreamingResponse(refusal(), media_type="text/event-stream")
        if "late" in query:
            # A result, then an errors frame: the errors frame is a result, not a request error.
            async def late():
                yield f"data: {json.dumps(_EVENTS[0])}\n\n"
                yield 'data: {"errors": [{"message": "mid-stream"}]}\n\n'

            return StreamingResponse(late(), media_type="text/event-stream")
        if "missing" in query:
            return JSONResponse({"errors": [{"message": "Cannot query field 'missing'"}]})
        if query.lstrip().startswith("subscription"):

            async def frames():
                for event in _EVENTS:
                    yield f"data: {json.dumps(event)}\n\n"
                if "forever" in query:
                    import asyncio

                    await asyncio.Event().wait()

            return StreamingResponse(frames(), media_type="text/event-stream")
        return JSONResponse({"data": {"orders": [{"id": 1}]}})

    app.include_router(ws_router)
    return app


def _connect(client: TestClient, **kw):
    return client.websocket_connect("/data/graphql", subprotocols=[GRAPHQL_TRANSPORT_WS], **kw)


def _init(ws, payload: dict | None = None) -> None:
    ws.send_json({"type": "connection_init", **({"payload": payload} if payload else {})})
    assert ws.receive_json() == {"type": "connection_ack"}


def test_a_subscription_is_streamed_as_next_messages_then_complete():
    seen: list[dict] = []
    with TestClient(_app(seen)) as client, _connect(client) as ws:
        assert ws.accepted_subprotocol == GRAPHQL_TRANSPORT_WS
        _init(ws, {"headers": {"X-Provisa-Role": "analyst"}})
        ws.send_json(
            {
                "id": "1",
                "type": "subscribe",
                "payload": {"query": "subscription { orders { id } }", "variables": {"a": 1}},
            }
        )
        assert ws.receive_json() == {"id": "1", "type": "next", "payload": _EVENTS[0]}
        assert ws.receive_json() == {"id": "1", "type": "next", "payload": _EVENTS[1]}
        assert ws.receive_json() == {"id": "1", "type": "complete"}
    assert seen[0]["body"] == {"query": "subscription { orders { id } }", "variables": {"a": 1}}
    # The connection_init headers are the request's HTTP headers.
    assert seen[0]["headers"]["x-provisa-role"] == "analyst"


def test_flat_connection_params_are_headers_too():
    seen: list[dict] = []
    with TestClient(_app(seen)) as client, _connect(client) as ws:
        _init(ws, {"Authorization": "Bearer t0k", "headers": {"X-Provisa-Role": "analyst"}})
        ws.send_json({"id": "q", "type": "subscribe", "payload": {"query": "{ orders { id } }"}})
        assert ws.receive_json()["type"] == "next"
        assert ws.receive_json() == {"id": "q", "type": "complete"}
    assert seen[0]["headers"]["authorization"] == "Bearer t0k"
    assert seen[0]["headers"]["x-provisa-role"] == "analyst"


def test_a_refused_role_is_an_error_message_at_subscribe():
    with TestClient(_app([])) as client, _connect(client) as ws:
        _init(ws, {"headers": {"X-Provisa-Role": "nobody"}})
        ws.send_json(
            {"id": "1", "type": "subscribe", "payload": {"query": "subscription { orders { id } }"}}
        )
        assert ws.receive_json() == {
            "id": "1",
            "type": "error",
            "payload": [
                {
                    "message": "Role 'nobody' is not assigned",
                    "extensions": {"code": "auth.role_not_assigned"},
                }
            ],
        }
        # The socket stays open: another operation is still served.
        ws.send_json({"type": "ping"})
        assert ws.receive_json() == {"type": "pong"}


def test_a_document_that_does_not_validate_is_an_error_message():
    with TestClient(_app([])) as client, _connect(client) as ws:
        _init(ws)
        ws.send_json(
            {"id": "1", "type": "subscribe", "payload": {"query": "subscription { missing }"}}
        )
        assert ws.receive_json() == {
            "id": "1",
            "type": "error",
            "payload": [{"message": "Cannot query field 'missing'"}],
        }


def test_a_stream_refused_before_execution_is_an_error_message():
    with TestClient(_app([])) as client, _connect(client) as ws:
        _init(ws)
        ws.send_json(
            {"id": "1", "type": "subscribe", "payload": {"query": "subscription { refused }"}}
        )
        assert ws.receive_json() == {
            "id": "1",
            "type": "error",
            "payload": [{"message": "Unknown subscription field: 'refused'"}],
        }
        ws.send_json({"type": "ping"})
        assert ws.receive_json() == {"type": "pong"}


def test_an_errors_frame_after_a_first_result_stays_a_next_message():
    with TestClient(_app([])) as client, _connect(client) as ws:
        _init(ws)
        ws.send_json({"id": "1", "type": "subscribe", "payload": {"query": "subscription late"}})
        assert ws.receive_json() == {"id": "1", "type": "next", "payload": _EVENTS[0]}
        assert ws.receive_json() == {
            "id": "1",
            "type": "next",
            "payload": {"errors": [{"message": "mid-stream"}]},
        }
        assert ws.receive_json() == {"id": "1", "type": "complete"}


def test_complete_from_the_client_ends_a_running_subscription():
    with TestClient(_app([])) as client, _connect(client) as ws:
        _init(ws)
        sub = {"query": "subscription forever { orders { id } }"}
        ws.send_json({"id": "1", "type": "subscribe", "payload": sub})
        assert ws.receive_json()["type"] == "next"
        assert ws.receive_json()["type"] == "next"
        ws.send_json({"id": "1", "type": "complete"})
        # The id is free again once the stream has ended.
        ws.send_json({"id": "1", "type": "subscribe", "payload": {"query": "{ orders { id } }"}})
        assert ws.receive_json() == {
            "id": "1",
            "type": "next",
            "payload": {"data": {"orders": [{"id": 1}]}},
        }


def test_ping_is_answered_with_pong_carrying_its_payload():
    with TestClient(_app([])) as client, _connect(client) as ws:
        ws.send_json({"type": "ping", "payload": {"t": 1}})
        assert ws.receive_json() == {"type": "pong", "payload": {"t": 1}}


def _closed_with(ws, code: int) -> None:
    with pytest.raises(WebSocketDisconnect) as closed:
        ws.receive_json()
    assert closed.value.code == code


def test_a_socket_without_the_subprotocol_is_closed_4406():
    with TestClient(_app([])) as client, client.websocket_connect("/data/graphql") as ws:
        _closed_with(ws, 4406)


def test_subscribe_before_connection_ack_is_closed_4401():
    with TestClient(_app([])) as client, _connect(client) as ws:
        ws.send_json({"id": "1", "type": "subscribe", "payload": {"query": "{ orders { id } }"}})
        _closed_with(ws, 4401)


def test_a_second_connection_init_is_closed_4429():
    with TestClient(_app([])) as client, _connect(client) as ws:
        _init(ws)
        ws.send_json({"type": "connection_init"})
        _closed_with(ws, 4429)


def test_a_duplicate_running_id_is_closed_4409():
    with TestClient(_app([])) as client, _connect(client) as ws:
        _init(ws)
        sub = {"query": "subscription forever { orders { id } }"}
        ws.send_json({"id": "1", "type": "subscribe", "payload": sub})
        assert ws.receive_json()["type"] == "next"
        assert ws.receive_json()["type"] == "next"
        ws.send_json({"id": "1", "type": "subscribe", "payload": sub})
        _closed_with(ws, 4409)


@pytest.mark.parametrize(
    "message",
    [
        "not json",
        json.dumps(["a list"]),
        json.dumps({"type": "next", "id": "1", "payload": {}}),
        json.dumps({"type": "subscribe", "id": "", "payload": {"query": "{ a }"}}),
        json.dumps({"type": "subscribe", "id": "1", "payload": {"variables": {}}}),
        json.dumps({"type": "subscribe", "id": "1", "payload": {"query": "{ a }", "variables": 3}}),
    ],
)
def test_an_invalid_message_is_closed_4400(message: str):
    with TestClient(_app([])) as client, _connect(client) as ws:
        _init(ws)
        ws.send_text(message)
        _closed_with(ws, 4400)


def test_no_connection_init_in_time_is_closed_4408(monkeypatch: pytest.MonkeyPatch):
    from provisa.api.data import subscription_ws

    monkeypatch.setattr(subscription_ws, "CONNECTION_INIT_WAIT_SECONDS", 0.05)
    with TestClient(_app([])) as client, _connect(client) as ws:
        _closed_with(ws, 4408)


def test_connection_headers_override_the_handshake_and_drop_transport_headers():
    handshake = [
        (b"host", b"acme.provisa.dev"),
        (b"upgrade", b"websocket"),
        (b"connection", b"Upgrade"),
        (b"sec-websocket-key", b"k"),
        (b"sec-websocket-protocol", b"graphql-transport-ws"),
        (b"x-provisa-role", b"analyst"),
    ]
    headers = dict(
        connection_headers(handshake, {"headers": {"X-Provisa-Role": "east"}}, b'{"q":1}')
    )
    assert headers == {
        b"host": b"acme.provisa.dev",
        b"x-provisa-role": b"east",
        b"content-type": b"application/json",
        b"accept": b"application/json",
        b"content-length": b"7",
    }


@pytest.mark.parametrize(
    "payload",
    [{"headers": "x"}, {"headers": {"a": 1}}, {"retries": 3}, ["not", "an", "object"]],
)
def test_a_connection_init_payload_that_is_not_headers_is_refused(payload):
    with pytest.raises(ProtocolError):
        connection_headers([], payload, b"")


def test_sse_data_frames_are_split_and_joined():
    frames, rest = sse_data_frames(': connected\n\ndata: {"a":\ndata: 1}\n\ndata: {"b"')
    assert frames == [{"a": 1}]
    assert rest == 'data: {"b"'


def test_an_sse_field_other_than_data_is_refused():
    with pytest.raises(ProtocolError):
        sse_data_frames('event: stream_error\ndata: {"a": 1}\n\n')
